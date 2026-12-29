#!/usr/bin/env python3
"""
verdi_batch.py -- headless Verdi Tcl wrapper for causal/source queries.

Validated on Verdi L-2016.06-1 with `verdi -batch` (no DISPLAY).

Commands:
  driver  : srcTraceDriver (static driver candidates -> scope/file/line)
  load    : srcTraceLoad
  source  : srcGetFileName + srcGetDefLine (+ read source lines)
  temporal: tfgBehaviorAnalysis + tfgGenerate + tfgPrint (PostScript)

The first three are compact text and suitable for an MCP tool. Temporal Flow
produces a visual flow graph (PostScript) unless using tfgTrX batchOutput.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

VERDI = os.environ.get("WDBG_VERDI") or (
    os.path.join(os.environ["VERDI_HOME"], "bin", "verdi")
    if os.environ.get("VERDI_HOME")
    else "/home/eda/synopsys/verdi/bin/verdi"
)
FSDB2VCD = os.environ.get("WDBG_FSDB2VCD") or (
    os.path.join(os.environ["VERDI_HOME"], "bin", "fsdb2vcd")
    if os.environ.get("VERDI_HOME")
    else "/home/eda/synopsys/verdi/bin/fsdb2vcd"
)
UNITS_NS = {"fs": 1e-6, "ps": 1e-3, "ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9}


def _env():
    env = dict(os.environ)
    env.setdefault("VERDI_HOME", "/home/eda/synopsys/verdi")
    env.setdefault("NOVAS_HOME", env["VERDI_HOME"])
    env.setdefault("SNPSLMD_LICENSE_FILE", "27000@localhost.localdomain")
    env.setdefault("LM_LICENSE_FILE", env["SNPSLMD_LICENSE_FILE"])
    return env


def tcl_quote(s):
    s = str(s)
    if s == "":
        return "{}"
    # braces are safe for all Verilog/Tcl metacharacters except braces/backslash
    if "{" in s or "}" in s or "\\" in s:
        return "{" + s.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}") + "}"
    return "{" + s + "}"


def _run(script, cwd, timeout=240):
    with tempfile.NamedTemporaryFile("w", suffix=".tcl", prefix="vbatch_",
                                     dir=cwd, delete=False, encoding="utf-8") as f:
        f.write(script)
        spath = f.name
    log = os.path.join(cwd, "verdi_batch.log")
    try:
        p = subprocess.run(
            [VERDI, "-batch", "-nologo", "-play", spath],
            cwd=cwd, env=_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        out = p.stdout.decode("utf-8", "replace")
        with open(log, "w", encoding="utf-8") as f:
            f.write(out)
        return p.returncode, out
    finally:
        try:
            os.unlink(spath)
        except OSError:
            pass


def _markers(out):
    d = {}
    # Verdi sometimes prints its own text without a trailing newline, so a
    # marker can follow a warning on the same line. Parse anywhere.
    for m in re.finditer(r"@@([A-Za-z0-9_]+)=(.*?)(?=@@[A-Za-z0-9_]+=|\Z)", out, re.S):
        d[m.group(1)] = m.group(2).strip()
    return d


def _make_filelist(filelist, design):
    paths = []
    if filelist:
        paths.append(os.path.abspath(filelist))
        return paths[0], os.path.dirname(paths[0]) or os.getcwd(), None
    if not design:
        raise ValueError("need --filelist or --design")
    # design may be repeated; create a filelist in a temp dir
    td = tempfile.mkdtemp(prefix="wdbg_design_")
    fl = os.path.join(td, "design.f")
    with open(fl, "w", encoding="utf-8") as f:
        for p in design:
            f.write(os.path.abspath(p) + "\n")
    return fl, td, td


def _modal(args):
    return bool(getattr(args, "_use_session", False))


def _open(args):
    """Return (session|None, cwd, cleanup_dir|None, filelist|None)."""
    if _modal(args):
        from verdi_session import get_session
        if not args.filelist and not args.design:
            raise ValueError("need --filelist or --design")
        sess = get_session(top=args.top, filelist=args.filelist,
                           design=args.design, fsdb=args.fsdb, lang=args.lang)
        # Keep relative source paths and default output paths anchored to the
        # filelist directory, exactly like the one-shot path below.
        cwd = (os.path.dirname(os.path.abspath(args.filelist))
               if args.filelist else sess.dir)
        return sess, cwd, None, None
    fl, cwd, cleanup = _make_filelist(args.filelist, args.design)
    return None, cwd, cleanup, fl


def _exec(args, body, sess, cwd, fl, timeout=240):
    if sess is not None:
        return sess.call("\n".join(body) + "\n", timeout=timeout)
    out = _run(build_script(args.top, fl, args.fsdb, args.lang, body), cwd, timeout=timeout)
    return _markers(out[1])


def _scale_ns(fsdb):
    try:
        p = subprocess.run([FSDB2VCD, fsdb, "-summary"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=60, env=_env())
        text = p.stdout.decode("utf-8", "replace")
        m = re.search(r"scale unit\s*:\s*1\s*([a-zA-Z]+)", text)
        return UNITS_NS.get(m.group(1).lower(), 1.0) if m else 1.0
    except Exception:
        return 1.0


def _time_ticks(text, fsdb):
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)", str(text).strip())
    if not m:
        raise ValueError("bad --time (use e.g. 465ns)")
    unit = m.group(2).lower() or "ns"
    return int(round(float(m.group(1)) * UNITS_NS[unit] / _scale_ns(fsdb)))


def build_script(top, filelist, fsdb, lang, body):
    imp_lang = "-sv" if lang in ("sv", "systemverilog") else "-verilog"
    if fsdb:
        fsdb = os.path.abspath(fsdb)
    lines = [
        "proc emit {k v} { puts \"@@${k}=${v}\" }",
        "proc safe {body} {",
        "  set rc [catch {uplevel 1 $body} msg]",
        "  if {$rc} { emit ERROR $msg; emit OK 0 } else { emit OK 1 }",
        "  return $msg",
        "}",
        "emit IMPORT 0",
        f"set r [catch {{debImport {imp_lang} -top {tcl_quote(top)} -f {tcl_quote(filelist)}}} msg]",
        "if {$r} { emit IMPORT 0; emit ERROR $msg; exit } else { emit IMPORT 1 }",
    ]
    if fsdb:
        lines += [
            f"set r [catch {{debLoadSimResult {tcl_quote(fsdb)}}} msg]",
            "if {$r} { emit LOAD 0; emit ERROR $msg; exit } else { emit LOAD 1 }",
        ]
    lines += body
    lines += ["exit"]
    return "\n".join(lines) + "\n"


def run_driver(args):
    sess, cwd, cleanup, fl = _open(args)
    try:
        scope = args.signal.replace("/", ".").rsplit(".", 1)[0] if "." in args.signal.replace("/", ".") else "."
        body = [
            f"set sig {tcl_quote(args.signal)}",
            f"set scope {tcl_quote(scope)}",
            "set w [srcCreateWindow -scope $scope]",
            "set r [catch {srcTraceDriver -win $w $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "if {$msg eq \"0\" || $msg eq \"\"} { emit FOUND 0; emit OK 1; exit }",
            "emit FOUND 1",
            "emit RAW $msg",
            "lassign $msg scope file line",
            "emit SCOPE $scope",
            "emit FILE $file",
            "emit LINE $line",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        if m.get("FOUND") != "1":
            return {"ok": True, "found": False, "signal": args.signal}
        return {"ok": True, "found": True, "signal": args.signal,
                "scope": m.get("SCOPE"), "file": _resolve_relative(m.get("FILE"), cwd),
                "line": int(m["LINE"]) if m.get("LINE", "").isdigit() else m.get("LINE")}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_load(args):
    sess, cwd, cleanup, fl = _open(args)
    try:
        scope = args.signal.replace("/", ".").rsplit(".", 1)[0] if "." in args.signal.replace("/", ".") else "."
        body = [
            f"set sig {tcl_quote(args.signal)}",
            f"set scope {tcl_quote(scope)}",
            "set w [srcCreateWindow -scope $scope]",
            "set r [catch {srcTraceLoad -win $w $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "if {$msg eq \"0\" || $msg eq \"\"} { emit FOUND 0; emit OK 1; exit }",
            "emit FOUND 1",
            "emit RAW $msg",
            "lassign $msg scope file line",
            "emit SCOPE $scope",
            "emit FILE $file",
            "emit LINE $line",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        if m.get("FOUND") != "1":
            return {"ok": True, "found": False, "signal": args.signal}
        return {"ok": True, "found": True, "signal": args.signal,
                "scope": m.get("SCOPE"), "file": _resolve_relative(m.get("FILE"), cwd),
                "line": int(m["LINE"]) if m.get("LINE", "").isdigit() else m.get("LINE")}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_source(args):
    sess, cwd, cleanup, fl = _open(args)
    try:
        body = [
            f"set sig {tcl_quote(args.signal)}",
            "set r [catch {srcGetFileName $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "emit FILE $msg",
            "set r [catch {srcGetDefLine $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "emit LINE $msg",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        file_ = m.get("FILE")
        line = int(m["LINE"]) if m.get("LINE", "").isdigit() else None
        # resolve relative file path against Verdi's cwd
        if file_ and not os.path.isabs(file_):
            file_ = os.path.normpath(os.path.join(cwd, file_))
        lines_out = []
        if file_ and line and os.path.exists(file_):
            with open(file_, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.read().splitlines()
            lo = max(1, line - args.context)
            hi = min(len(all_lines), line + args.context)
            for n in range(lo, hi + 1):
                lines_out.append({"line": n, "text": all_lines[n - 1]})
        return {"ok": True, "signal": args.signal, "file": file_,
                "line": line, "lines": lines_out}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_temporal(args):
    if not args.fsdb:
        raise ValueError("--fsdb is required for Temporal Flow")
    sess, cwd, cleanup, fl = _open(args)
    try:
        if args.out:
            out_base = os.path.abspath(args.out)
        elif sess is not None:
            out_base = os.path.join(cwd, "verdi_temporal")
        else:
            out_base = os.path.abspath("verdi_temporal")
        body = [
            f"set scope {tcl_quote(args.scope)}",
            f"set ref {tcl_quote(args.ref)}",
            f"emit BA [catch {{tfgBehaviorAnalysis -scope $scope -loopUnroll 0 -clockSkew 0}} msg]",
            "if {$msg ne \"1\" && $msg ne \"0\"} { emit ERROR $msg }",
            f"emit GEN [catch {{tfgGenerate -scope $scope -ref $ref -startWithStmt -schFG -loopUnroll 0 -clockSkew 0}} msg]",
            "emit GENMSG $msg",
            "set w [tfgGetWindow]",
            "emit WIN $w",
            f"emit PRINT [catch {{tfgPrint -win $w -file {tcl_quote(out_base)} -orient landscape -paper A4}} msg]",
            "emit PRINTMSG $msg",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        return {"ok": True, "ba": m.get("BA"), "gen": m.get("GEN"),
                "win": m.get("WIN"), "print": m.get("PRINT"),
                "ps": out_base + ".ps",
                "raw": m}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_active(args):
    """Trace the real/active driver at a specific simulation time."""
    if not args.fsdb:
        raise ValueError("--fsdb is required for active trace")
    sess, cwd, cleanup, fl = _open(args)
    try:
        ticks = _time_ticks(args.time, args.fsdb)
        scope = args.scope
        if not scope:
            parts = args.signal.replace("/", ".").split(".")
            scope = ".".join(parts[:-1]) if len(parts) > 1 else "."
        body = [
            f"set sig {tcl_quote(args.signal)}",
            f"set scope {tcl_quote(scope)}",
            "set w [srcCreateWindow -scope $scope]",
            "emit WIN $w",
            f"set r [catch {{srcSetCursorTime {ticks}}} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "emit TIME $msg",
            "set r [catch {srcActiveTrace -win $w $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "if {$msg eq \"0\" || $msg eq \"\"} { emit FOUND 0; emit OK 1; exit }",
            "emit FOUND 1",
            "emit RAW $msg",
            "lassign $msg tscope file line",
            "emit SCOPE $tscope",
            "emit FILE $file",
            "emit LINE $line",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        if m.get("FOUND") != "1":
            return {"ok": True, "found": False, "signal": args.signal, "time": args.time}
        return {"ok": True, "found": True, "signal": args.signal, "time": args.time,
                "scope": m.get("SCOPE"), "file": _resolve_relative(m.get("FILE"), cwd),
                "line": int(m["LINE"]) if m.get("LINE", "").isdigit() else m.get("LINE")}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_fsm(args):
    """List FSM instances (via NPI netlist) and optionally extract nState report."""
    if args.instance and not args.fsdb:
        raise ValueError("--fsdb is required when --instance is given")
    sess, cwd, cleanup, fl = _open(args)
    try:
        out = os.path.abspath(args.out) if args.out else None
        body = [
            "set ::fsmnames {}",
            "proc walk_inst {h depth} {",
            "  if {$depth > 8} { return }",
            "  set rc [catch {npi_nl_iterate -type npiNlInst -refHandle $h} itr]",
            "  if {$rc != 0 || $itr eq \"\"} { return }",
            "  while {[set c [npi_nl_scan -iterator $itr]] ne \"\"} {",
            "    set ty [npi_nl_get -property npiNlInstType -object $c]",
            "    set nm [npi_nl_get_str -property npiNlFullName -object $c]",
            "    if {$ty == 4} { lappend ::fsmnames $nm }",
            "    walk_inst $c [expr {$depth + 1}]",
            "    npi_nl_release_handle -object $c",
            "  }",
            "}",
            f"set top [npi_nl_handle_by_name -name {tcl_quote(args.top)}]",
            "if {$top eq \"\"} { emit OK 0; emit ERROR \"top not found\"; exit }",
            "walk_inst $top 0",
            "emit FSM_COUNT [llength $::fsmnames]",
            "set i 0",
            "foreach n $::fsmnames { emit FSM_$i $n; incr i }",
            "emit OK 1",
        ]
        if args.instance:
            out_name = out or os.path.join(cwd, "fsm_report.log")
            body += [
                f"set inst {tcl_quote(args.instance)}",
                f"set r [catch {{fsmAnalyzeFSM -instance $inst -fsdb {tcl_quote(os.path.abspath(args.fsdb)) if args.fsdb else ''} -output {tcl_quote(out_name)}}} msg]",
                "emit FSM_RC $r",
                "emit FSM_MSG $msg",
            ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        n = int(m.get("FSM_COUNT", "0") or 0)
        names = [m.get("FSM_%d" % i) for i in range(n)]
        res = {"ok": True, "fsm_count": n, "instances": names}
        if args.instance:
            report = ""
            rp = out or os.path.join(cwd, "fsm_report.log")
            try:
                with open(rp, "r", encoding="utf-8", errors="replace") as f:
                    report = f.read()
            except OSError:
                report = ""
            if len(report) > args.max_chars:
                report = report[:args.max_chars]
                res["truncated"] = True
            res["instance"] = args.instance
            res["report"] = report
            res["report_chars"] = len(report)
        return res
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def run_connect(args):
    """Return all connectivity signals for a signal (srcGetConnectedSignalList)."""
    sess, cwd, cleanup, fl = _open(args)
    try:
        body = [
            f"set sig {tcl_quote(args.signal)}",
            "set r [catch {srcGetConnectedSignalList $sig} msg]",
            "if {$r} { emit OK 0; emit ERROR $msg; exit }",
            "emit COUNT 0",
            "set i 0",
            "set flat [string map {\"{\" \"\" \"}\" \"\"} $msg]",
            "foreach s $flat {",
            "  emit CONN_$i $s",
            "  incr i",
            "}",
            "emit COUNT $i",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        n = int(m.get("COUNT", "0") or 0)
        return {"ok": True, "signal": args.signal,
                "count": n, "signals": [m.get("CONN_%d" % i) for i in range(n)]}
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def _parse_trx(text):
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    root = lines[0].strip() if lines else None
    causes = []
    trace = []
    for ln in lines[1:]:
        s = ln.strip()
        if s.startswith("-->"):
            trace.append(s[3:].strip())
        elif s.startswith("--"):
            parts = re.split(r"\s{2,}", s[2:].strip())
            if len(parts) >= 3:
                sig, t, reason = parts[0], parts[1], "  ".join(parts[2:])
            elif len(parts) == 2:
                sig, t = parts
                reason = ""
            else:
                sig, t, reason = s[2:].strip(), None, ""
            causes.append({"signal": sig, "time": t, "reason": reason})
    return root, causes, trace


def _resolve_relative(file_, base):
    if not file_:
        return file_
    if os.path.isabs(file_):
        return file_
    p = os.path.normpath(os.path.join(base, file_))
    return p if os.path.exists(p) else file_


def run_trx(args):
    """Trace an X value back to its root cause with tfgTrX (batch)."""
    if not args.fsdb:
        raise ValueError("--fsdb is required for X trace")
    fsdb = os.path.abspath(args.fsdb)
    ticks = _time_ticks(args.time, fsdb)
    scope = args.scope
    if not scope:
        sig = args.signal.replace("/", ".")
        scope = sig.rsplit(".", 1)[0] if "." in sig else "."
    sess, cwd, cleanup, fl = _open(args)
    try:
        out = os.path.abspath(args.out) if args.out else os.path.join(cwd, "trx.rst")
        # tfgTrX may append to an existing file; start clean so stale data
        # cannot be mistaken for this run's result.
        try:
            os.unlink(out)
        except FileNotFoundError:
            pass
        opts = []
        if args.show_trace_path:
            opts.append("-showTracePath")
        if args.no_bbox:
            opts.append("-noBBox")
        if args.trace_non_trig_x:
            opts.append("-traceNonTrigX")
        if args.vc_only:
            opts.append("-vcOnly")
        if args.snap_vc:
            opts.append("-snapVC")
        if args.max_lev is not None:
            opts.append("-maxLev %d" % args.max_lev)
        body = [
            f"set sig {tcl_quote(args.signal)}",
            f"set scope {tcl_quote(scope)}",
            f"emit SETUP [catch {{tfgSetupTFV}} msg]",
            f"emit BA [catch {{tfgBehaviorAnalysis -scope $scope -loopUnroll 0 -clockSkew 0}} msg]",
            "set w [tfgGetWindow]",
            "emit WIN $w",
            f"set rc [catch {{tfgTrX -win $w -folder {tcl_quote(scope + '#' + str(ticks))} "
            f"-time {ticks} $sig -batchOutput {tcl_quote(out)} -causeCnt {int(args.cause_cnt)} "
            f"{' '.join(opts)}}} msg]",
            "emit TRX $rc",
            "emit TRXMSG $msg",
            "emit OK 1",
        ]
        m = _exec(args, body, sess, cwd, fl)
        if m.get("ERROR"):
            return {"ok": False, "error": m["ERROR"]}
        try:
            with open(out, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            raw = ""
        root, causes, trace = _parse_trx(raw)
        res = {
            "ok": True,
            "signal": args.signal,
            "time": args.time,
            "ticks": ticks,
            "scope": scope,
            "found": bool(causes),
            "root": root,
            "causes": causes,
            "trace_path": trace,
            "rst": out,
            "raw_chars": len(raw),
        }
        if not causes:
            res["note"] = "tfgTrX produced no cause; check that the signal is X at this time and scope is right"
        if m.get("TRXMSG") not in (None, "1", "0"):
            res["trx_msg"] = m.get("TRXMSG")
        return res
    finally:
        if cleanup:
            import shutil
            shutil.rmtree(cleanup, ignore_errors=True)


def build_parser():
    p = argparse.ArgumentParser(description="headless Verdi causal queries")
    sub = p.add_subparsers(dest="cmd", required=True)
    common = {
        "top": {"required": True},
        "filelist": {"default": None},
        "design": {"action": "append", "default": None},
        "fsdb": {"default": None},
        "lang": {"choices": ["verilog", "sv"], "default": "verilog"},
    }
    for name, fn, need_signal in [
        ("driver", run_driver, True), ("load", run_load, True),
        ("source", run_source, True), ("temporal", run_temporal, False),
        ("active", run_active, True), ("fsm", run_fsm, False),
        ("connect", run_connect, True), ("trx", run_trx, True)]:
        sp = sub.add_parser(name)
        sp.set_defaults(func=fn)
        for k, v in common.items():
            sp.add_argument("--" + k, **v)
        if need_signal:
            sp.add_argument("--signal", required=True)
        if name == "temporal":
            sp.add_argument("--scope", required=True)
            sp.add_argument("--ref", required=True,
                            help="signal#time, e.g. tb.dut.crc#465000 (FSDB ticks)")
        if name == "source":
            sp.add_argument("--context", type=int, default=8)
        if name == "active":
            sp.add_argument("--time", required=True, help="e.g. 465ns")
            sp.add_argument("--scope", default=None,
                            help="scope for an nTrace window (default: parent of signal)")
        if name == "temporal":
            sp.add_argument("--out", default=None,
                            help="PostScript output base path (default ./verdi_temporal)")
        if name == "fsm":
            sp.add_argument("--instance", default=None,
                            help="FSM instance from NPI listing to analyze")
            sp.add_argument("--out", default=None, help="nState report output path")
            sp.add_argument("--max-chars", type=int, default=4000)
        if name == "trx":
            sp.add_argument("--time", required=True, help="X time, e.g. 25ns")
            sp.add_argument("--scope", default=None,
                            help="working scope for behavior analysis (default parent of signal)")
            sp.add_argument("--out", default=None, help="traceX .rst output path")
            sp.add_argument("--cause-cnt", type=int, default=1,
                            help="1=first cause, 0=all causes")
            sp.add_argument("--max-lev", type=int, default=None)
            sp.add_argument("--show-trace-path", action="store_true", default=True)
            sp.add_argument("--hide-trace-path", dest="show_trace_path",
                            action="store_false")
            sp.add_argument("--no-bbox", action="store_true", default=True)
            sp.add_argument("--allow-bbox", dest="no_bbox", action="store_false")
            sp.add_argument("--trace-non-trig-x", action=argparse.BooleanOptionalAction,
                            default=False)
            sp.add_argument("--vc-only", action=argparse.BooleanOptionalAction,
                            default=False)
            sp.add_argument("--snap-vc", action=argparse.BooleanOptionalAction,
                            default=False)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        out = args.func(args)
        print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    except Exception as e:
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
