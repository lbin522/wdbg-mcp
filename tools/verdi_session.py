#!/usr/bin/env python3
"""
Persistent headless Verdi batch session.

One `verdi -batch -play server.tcl` process loads design + FSDB once, then
serves Tcl request files from a private directory. This removes the ~3 s
reload cost paid by verdi_batch.py's one-shot mode.

Protocol (private directory):
  ready.txt   written once after debImport/debLoadSimResult succeeds
  req.tcl     client publishes an atomically-renamed Tcl snippet
  run.tcl     server's claimed copy
  resp.txt    `@@KEY=value` lines, terminated by `@@DONE=1`

Only the fixed operations emitted by verdi_batch.py are sent; this is not a
general Tcl shell exposed to a model.
"""
from __future__ import annotations

import atexit
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

MAX_SESSIONS = int(os.environ.get("WDBG_SESSION_MAX", "4"))
SESSION_ROOT = os.environ.get("WDBG_SESSION_ROOT") or tempfile.gettempdir()

_SESSIONS = {}
_LOCK = threading.Lock()


def _verdi_env():
    from verdi_batch import _env
    return _env()


def _q(s):
    from verdi_batch import tcl_quote
    return tcl_quote(s)


def _verdi_bin():
    from verdi_batch import VERDI
    return VERDI


def _server_tcl(top, filelist, fsdb, lang, sessdir, parent_pid, idle_limit):
    imp = "-sv" if lang in ("sv", "systemverilog") else "-verilog"
    lines = [
        "proc emit {k v} {",
        "  if {![info exists ::resp_fh]} { return }",
        "  set s [string map [list \"\\\\\" \"\\\\\\\\\" \"\\n\" \"\\\\n\"] $v]",
        "  puts $::resp_fh \"@@${k}=${s}\"",
        "  flush $::resp_fh",
        "}",
        "proc ready {status msg} {",
        "  set f [open [file join $::sessdir ready.txt] w]",
        "  puts $f \"@@STATUS=$status\"",
        "  if {$msg ne \"\"} { puts $f \"@@MSG=$msg\" }",
        "  close $f",
        "}",
        "proc poll {} {",
        "  set req [file join $::sessdir req.tcl]",
        "  if {[file exists $req]} {",
        "    set run [file join $::sessdir run.tcl]",
        "    if {[catch {file rename -force $req $run}]} { after 20 poll; return }",
        "    set ::resp_fh [open [file join $::sessdir resp.txt] w]",
        "    set ::last_activity [clock seconds]",
        "    set rc [catch {source $run} msg]",
        "    puts $::resp_fh \"@@DONE=1\"",
        "    if {$rc != 0 && $rc != 2} {",
        "      set s [string map [list \"\\\\\" \"\\\\\\\\\" \"\\n\" \"\\\\n\"] $msg]",
        "      puts $::resp_fh \"@@FATAL=${s}\"",
        "    }",
        "    close $::resp_fh",
        "    catch {file delete -force $run}",
        "  }",
        "  if {[clock seconds] - $::last_check >= 1} {",
        "    set ::last_check [clock seconds]",
        "    if {![file exists [format \"/proc/%d\" $::parent_pid]]} { exit }",
        "    if {[clock seconds] - $::last_activity > $::idle_limit} { exit }",
        "  }",
        "  after 20 poll",
        "}",
        f"set ::sessdir {_q(sessdir)}",
        f"set ::parent_pid {int(parent_pid)}",
        f"set ::idle_limit {int(idle_limit)}",
        "set ::last_activity [clock seconds]",
        "set ::last_check [clock seconds]",
        "set ::resp_fh \"\"",
        "file delete -force [file join $::sessdir ready.txt]",
        "file delete -force [file join $::sessdir resp.txt]",
        "file delete -force [file join $::sessdir req.tcl]",
        "file delete -force [file join $::sessdir run.tcl]",
        f"set r [catch {{debImport {imp} -top {_q(top)} -f {_q(filelist)}}} msg]",
        "if {$r || $msg != 1} { ready ERROR \"debImport: $msg\"; exit }",
    ]
    if fsdb:
        lines += [
            f"set r [catch {{debLoadSimResult {_q(fsdb)}}} msg]",
            "if {$r || $msg != 1} { ready ERROR \"debLoadSimResult: $msg\"; exit }",
        ]
    lines += [
        "ready OK \"\"",
        "poll",
        "vwait ::forever",
    ]
    return "\n".join(lines) + "\n"


class Session:
    def __init__(self, top, filelist, design, fsdb, lang):
        self.lock = threading.Lock()
        self.top = top
        self.lang = lang
        self.dir = tempfile.mkdtemp(prefix="wdbg_vsess_", dir=SESSION_ROOT)
        # Build a filelist in the session dir if the caller gave source files.
        if filelist:
            self.filelist = os.path.abspath(filelist)
        else:
            self.filelist = os.path.join(self.dir, "design.f")
            with open(self.filelist, "w", encoding="utf-8") as f:
                for p in design or []:
                    f.write(os.path.abspath(p) + "\n")
        self.fsdb = os.path.abspath(fsdb) if fsdb else None
        server = os.path.join(self.dir, "server.tcl")
        with open(server, "w", encoding="utf-8") as f:
            f.write(_server_tcl(top, self.filelist, self.fsdb, lang, self.dir,
                                os.getpid(), int(os.environ.get("WDBG_SESSION_IDLE", "1800"))))
        self.log_path = os.path.join(self.dir, "server.log")
        self.log = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [_verdi_bin(), "-batch", "-nologo", "-play", server],
            cwd=self.dir, env=_verdi_env(),
            stdout=self.log, stderr=subprocess.STDOUT,
        )
        self._wait_ready(60)

    def _wait_ready(self, timeout):
        ready = os.path.join(self.dir, "ready.txt")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("verdi session exited early (%s); log: %s" %
                                   (self.proc.returncode, self.log_path))
            if os.path.exists(ready):
                with open(ready, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
                m = re.search(r"@@STATUS=(\w+)", text)
                if m:
                    if m.group(1) == "OK":
                        return
                    msg = re.search(r"@@MSG=(.*)", text)
                    raise RuntimeError("verdi session startup failed: %s" %
                                       (msg.group(1) if msg else text))
            time.sleep(0.02)
        raise RuntimeError("verdi session startup timed out; log: %s" % self.log_path)

    def call(self, body, timeout=120):
        if self.proc.poll() is not None:
            raise RuntimeError("verdi session is not running; log: %s" % self.log_path)
        # `exit` in a one-shot body would kill the persistent server.
        body = re.sub(r"\bexit\b", "return", body)
        with self.lock:
            resp = os.path.join(self.dir, "resp.txt")
            try:
                os.unlink(resp)
            except FileNotFoundError:
                pass
            req = os.path.join(self.dir, "req.tcl")
            tmp = os.path.join(self.dir, "req.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(body)
            os.replace(tmp, req)
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    raise RuntimeError("verdi session died during call; log: %s" % self.log_path)
                try:
                    with open(resp, "r", encoding="utf-8", errors="replace") as f:
                        text = f.read()
                except FileNotFoundError:
                    text = ""
                if "@@DONE=1" in text:
                    return _parse(text)
                time.sleep(0.01)
            raise RuntimeError("verdi session call timed out after %ss; log: %s" %
                               (timeout, self.log_path))

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            try:
                self.log.close()
            except Exception:
                pass
            shutil.rmtree(self.dir, ignore_errors=True)


def _parse(text):
    d = {}
    for line in text.splitlines():
        if not line.startswith("@@"):
            continue
        k, sep, v = line[2:].partition("=")
        if not sep:
            continue
        # undo emit()'s newline/backslash escaping
        v = v.replace("\\\\", "\x00").replace("\\n", "\n").replace("\x00", "\\")
        d[k] = v
    if d.get("FATAL"):
        raise RuntimeError("verdi session request failed: %s" % d["FATAL"])
    return d


def _key(top, filelist, design, fsdb, lang):
    def sig(p):
        a = os.path.abspath(p)
        return "%s@%s" % (a, _mtime(a))
    parts = [top or "", sig(filelist) if filelist else "",
             ",".join(sig(p) for p in (design or [])),
             sig(fsdb) if fsdb else "", lang or ""]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def get_session(top, filelist, design, fsdb, lang):
    key = _key(top, filelist, design, fsdb, lang)
    with _LOCK:
        sess = _SESSIONS.get(key)
        if sess is not None and sess.proc.poll() is None:
            return sess
        if sess is not None:
            try:
                sess.close()
            except Exception:
                pass
            _SESSIONS.pop(key, None)
        # Bound memory: close the least-recently-used session.
        if len(_SESSIONS) >= MAX_SESSIONS:
            oldest = next(iter(_SESSIONS))
            try:
                _SESSIONS.pop(oldest).close()
            except Exception:
                pass
        sess = Session(top, filelist, design, fsdb, lang)
        _SESSIONS[key] = sess
        return sess


def close_all():
    with _LOCK:
        for s in list(_SESSIONS.values()):
            try:
                s.close()
            except Exception:
                pass
        _SESSIONS.clear()


def session_count():
    with _LOCK:
        return len(_SESSIONS)


atexit.register(close_all)
