#!/usr/bin/env python3
"""
wdbg.py -- compact waveform queries for token-efficient AI debug.

Supported inputs:
  * VCD  : native streaming parser (Python stdlib only, selected signals only)
  * FSDB : wraps Synopsys fsdbreport / fsdbdebug (Verdi utilities)

Design goals:
  * Never print a whole waveform. Return only the requested signals/time window.
  * Compact JSON: column-oriented rows, hex for buses, ns timestamps.
  * Explicit truncation + continuation hint instead of silently huge output.
  * One query answers one hypothesis; output is small enough for LLM context.

Examples:
  wdbg.py signals wave.fsdb --scope tb.dut --limit 30
  wdbg.py table wave.fsdb --sig tb.dut.crc,tb.dut.state,tb.dut.out_valid \
         --t0 1000ns --t1 1500ns --step edge --clock tb.clk --max-rows 30
  wdbg.py changes wave.fsdb --sig tb.dut.rd_ptr,tb.dut.fifo_rd_data \
         --t0 9900ns --t1 10200ns --max-rows 20
  wdbg.py first wave.fsdb --sig tb.dut.out_valid --t0 0ns --t1 5000ns --equals 1
  wdbg.py first wave.vcd --when "tb.dut.state==3 & tb.dut.out_valid==1" \
         --t0 1000ns --t1 5000ns
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import os
import re
import subprocess
import sys
import tempfile

UNITS_NS = {"fs": 1e-6, "ps": 1e-3, "ns": 1.0, "us": 1e3, "ms": 1e6, "s": 1e9}

FSDBREPORT = os.environ.get("WDBG_FSDBREPORT") or (
    os.path.join(os.environ["VERDI_HOME"], "bin", "fsdbreport")
    if os.environ.get("VERDI_HOME")
    else "/home/eda/synopsys/verdi/bin/fsdbreport"
)
FSDBDEBUG = os.environ.get("WDBG_FSDBDEBUG") or (
    os.path.join(os.environ["VERDI_HOME"], "bin", "fsdbdebug")
    if os.environ.get("VERDI_HOME")
    else "/home/eda/synopsys/verdi/bin/fsdbdebug"
)
FSDB2VCD = os.environ.get("WDBG_FSDB2VCD") or (
    os.path.join(os.environ["VERDI_HOME"], "bin", "fsdb2vcd")
    if os.environ.get("VERDI_HOME")
    else "/home/eda/synopsys/verdi/bin/fsdb2vcd"
)


def parse_time_ns(text, default_unit="ns"):
    if text is None:
        return None
    s = str(text).strip()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)", s)
    if not m:
        raise ValueError("bad time: %r (use e.g. 1000ns, 1.5us, 250ps)" % text)
    unit = m.group(2).lower() or default_unit
    if unit not in UNITS_NS:
        raise ValueError("bad time unit: %r" % unit)
    return float(m.group(1)) * UNITS_NS[unit]


def fmt_ns(ns):
    if ns is None:
        return None
    # trim float noise; keep ps resolution
    v = round(ns, 3)
    return int(v) if abs(v - round(v)) < 1e-9 else v


def canon(name):
    """canonical dotted path, no leading slash"""
    s = name.strip().replace("\\", "/")
    s = s.replace("/", ".")
    return s.strip(".")


def expand_signal_arg(sig):
    if "," in sig:
        return [x.strip() for x in sig.split(",") if x.strip()]
    return [sig.strip()] if sig.strip() else []


def atomic_write(path, text):
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".wdbg_", dir=d, text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# VCD
# ---------------------------------------------------------------------------
class VcdHeader:
    def __init__(self):
        self.timescale_ns = 1.0
        self.sigs = []          # list of dict(name, width, id)
        self.id2sigs = {}       # id -> list of indices
        self.name2idx = {}


def parse_vcd_header(path):
    h = VcdHeader()
    scopes = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        pending = None
        for line in f:
            s = line.strip()
            if not s:
                continue
            if s.startswith("$timescale"):
                body = s[len("$timescale"):].replace("$end", "").strip()
                if not body:
                    pending = "timescale"
                else:
                    h.timescale_ns = _parse_timescale(body)
                continue
            if pending == "timescale":
                if "$end" in s:
                    body = s.replace("$end", "").strip()
                    if body:
                        h.timescale_ns = _parse_timescale(body)
                    pending = None
                else:
                    h.timescale_ns = _parse_timescale(s)
                continue
            if s.startswith("$scope"):
                parts = s.split()
                if len(parts) >= 3:
                    scopes.append(parts[2])
                continue
            if s.startswith("$upscope"):
                if scopes:
                    scopes.pop()
                continue
            if s.startswith("$var"):
                parts = s.split()
                # $var <type> <width> <id> <ref> [range] $end
                if len(parts) >= 5:
                    width = int(parts[2])
                    ident = parts[3]
                    ref = parts[4]
                    full = canon(".".join(scopes + [ref]))
                    idx = len(h.sigs)
                    h.sigs.append({"name": full, "width": width, "id": ident})
                    h.name2idx[full] = idx
                    h.id2sigs.setdefault(ident, []).append(idx)
                continue
            if s.startswith("$enddefinitions"):
                break
    return h


def _parse_timescale(body):
    m = re.search(r"([0-9]+)\s*([a-zA-Z]+)", body)
    if not m:
        return 1.0
    return float(m.group(1)) * UNITS_NS.get(m.group(2).lower(), 1.0)


def resolve_vcd_signal(h, sig):
    n = canon(sig)
    if n in h.name2idx:
        return h.name2idx[n]
    # allow suffix match uniquely: in_data -> tb.dut.in_data
    cands = [k for k in h.name2idx if k == n or k.endswith("." + n)]
    if len(cands) == 1:
        return h.name2idx[cands[0]]
    if not cands:
        raise KeyError("signal not found in VCD: %s" % sig)
    raise KeyError("ambiguous signal %s, candidates: %s" % (sig, ", ".join(cands[:8])))


def bin_to_display(bits, width):
    if bits is None:
        return "x" * width if width > 1 else "x"
    b = bits.lower()
    if width <= 1:
        return b[-1] if b else "x"
    if any(c not in "01" for c in b):
        return "b" + b
    val = int(b, 2)
    nhex = max(1, (width + 3) // 4)
    return format(val, "0%dx" % nhex)


def parse_vcd_events(path, h, wanted_ids, t0_ns, t1_ns):
    """Return (initial dict id->bits at t0, events dict id->[(ticks,bits)] for (t0,t1])."""
    ts = h.timescale_ns
    t0 = int(round(t0_ns / ts))
    t1 = int(round(t1_ns / ts))
    cur = {i: None for i in wanted_ids}
    events = {i: [] for i in wanted_ids}
    initial = None
    captured = False
    started = False
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            if not started:
                if s.startswith("$enddefinitions"):
                    started = True
                continue
            if s[0] == "#":
                try:
                    t = int(s[1:])
                except ValueError:
                    continue
                if t > t1:
                    if not captured:
                        initial = dict(cur)
                        captured = True
                    break
                if not captured and t > t0:
                    initial = dict(cur)
                    captured = True
                continue
            if s[0] == "$":
                continue
            if s[0] in "bB":
                parts = s.split()
                if len(parts) < 2:
                    continue
                bits, ident = parts[0][1:], parts[1]
                if ident not in cur:
                    continue
                cur[ident] = bits
                if captured:
                    events[ident].append((t, bits))
                continue
            if s[0] in "rR":
                parts = s.split()
                if len(parts) < 2:
                    continue
                ident = parts[1]
                if ident in cur:
                    cur[ident] = parts[0][1:]
                    if captured:
                        events[ident].append((t, cur[ident]))
                continue
            # scalar: <value><id>
            val, ident = s[0], s[1:]
            if ident in cur:
                cur[ident] = val
                if captured:
                    events[ident].append((t, val))
    if not captured:
        initial = dict(cur)
    return initial, events, t0, t1


def _value_at(initial, evs, t):
    k = bisect.bisect_right(evs, (t, "\uffff")) - 1
    return evs[k][1] if k >= 0 else initial


def _sample_vcd(path, h, wanted, t0_ns, t1_ns, step, clock, edge, period_ns, max_rows):
    """Produce table rows for VCD.
    Returns dict with sig, rows, v0, truncated, etc.
    """
    idxs = [resolve_vcd_signal(h, s) for s in wanted]
    ids = []
    for idx in idxs:
        ids.append(h.sigs[idx]["id"])
    cidx = resolve_vcd_signal(h, clock) if clock else None
    if cidx is not None:
        ids.append(h.sigs[cidx]["id"])
    wanted_ids = set(ids)
    initial, events, t0, t1 = parse_vcd_events(path, h, wanted_ids, t0_ns, t1_ns)
    ts = h.timescale_ns
    # Display initial values at t0
    def display_for(idx, ident, t=None):
        sig = h.sigs[idx]
        if t is None:
            v = initial.get(ident)
        else:
            v = _value_at(initial.get(ident), events.get(ident, []), t)
        return bin_to_display(v, sig["width"])

    sig_meta = [{"name": h.sigs[i]["name"], "w": h.sigs[i]["width"]} for i in idxs]
    v0 = {h.sigs[i]["name"]: display_for(i, h.sigs[i]["id"]) for i in idxs}
    rows = []
    truncated = False
    total_rows = None

    if step == "period":
        period = int(round(period_ns / ts))
        if period <= 0:
            raise ValueError("period must be > 0")
        samples = list(range(t0, t1 + 1, period))
        if len(samples) > max_rows:
            truncated = True
            samples = samples[:max_rows]
        total_rows = (t1 - t0) // period + 1
        for t in samples:
            row = [fmt_ns(t * ts)]
            for i in idxs:
                row.append(bin_to_display(_value_at(initial.get(h.sigs[i]["id"]), events.get(h.sigs[i]["id"], []), t), h.sigs[i]["width"]))
            rows.append(row)
    elif step == "edge":
        if cidx is None:
            raise ValueError("--step edge requires --clock")
        cid = h.sigs[cidx]["id"]
        target = "1" if edge == "pos" else "0"
        cevs = events.get(cid, [])
        prev = initial.get(cid)
        if prev is None:
            prev = "x"
        times = []
        for et, ev in cevs:
            if et < t0 or et > t1:
                continue
            if ev == target and prev != target:
                times.append(et)
            prev = ev
        total_rows = len(times)
        if len(times) > max_rows:
            truncated = True
            times = times[:max_rows]
        for t in times:
            row = [fmt_ns(t * ts)]
            for i in idxs:
                row.append(bin_to_display(_value_at(initial.get(h.sigs[i]["id"]), events.get(h.sigs[i]["id"], []), t), h.sigs[i]["width"]))
            rows.append(row)
    else:  # transitions: only timestamps where a selected signal changes
        evmap = {}
        for i in idxs:
            ident = h.sigs[i]["id"]
            for et, ev in events.get(ident, []):
                if t0 < et <= t1:
                    evmap.setdefault(et, set()).add(i)
        times = sorted(evmap)
        total_rows = len(times)
        if len(times) > max_rows:
            truncated = True
            times = times[:max_rows]
        for t in times:
            row = [fmt_ns(t * ts)]
            for i in idxs:
                row.append(bin_to_display(_value_at(initial.get(h.sigs[i]["id"]), events.get(h.sigs[i]["id"], []), t), h.sigs[i]["width"]))
            rows.append(row)

    out = {"fmt": "vcd", "step": step, "sig": sig_meta, "v0": v0, "rows": rows}
    if clock:
        out["clock"] = h.sigs[cidx]["name"] if cidx is not None else clock
        out["edge"] = edge
    if step == "period":
        out["period_ns"] = fmt_ns(period_ns)
    if truncated:
        out["truncated"] = True
        out["total_rows"] = total_rows
        out["hint"] = "narrow [t0,t1] or raise --max-rows"
    out["t0_ns"] = fmt_ns(t0_ns)
    out["t1_ns"] = fmt_ns(t1_ns)
    return out


def vcd_first(path, h, sigs, expr, t0_ns, t1_ns):
    """Find first time in window where expression is true. Very small expression language:
       atoms: SIG==VAL, SIG!=VAL; joined by & / && ; optional | / || (left-to-right).
    """
    idxs = []
    for s in sigs:
        idxs.append(resolve_vcd_signal(h, s))
    terms = _parse_expr(expr)
    ids = set(h.sigs[i]["id"] for i in idxs)
    for or_group in terms:
        for sig, _, _ in or_group:
            ids.add(h.sigs[resolve_vcd_signal(h, sig)]["id"])
    initial, events, t0, t1 = parse_vcd_events(path, h, ids, t0_ns, t1_ns)
    ts = h.timescale_ns

    # all timestamps where any referenced signal changes
    times = set()
    for ident in ids:
        for et, _ in events.get(ident, []):
            if t0 < et <= t1:
                times.add(et)
    # check initial state at t0 too
    candidates = [t0] + sorted(times)
    for t in candidates:
        vals = {}
        for ident in ids:
            vals[ident] = _value_at(initial.get(ident), events.get(ident, []), t)
        if _eval_expr(terms, h, vals):
            # return values of requested signals at this time
            out = {
                "fmt": "vcd",
                "found": True,
                "t_ns": fmt_ns(t * ts),
                "expr": expr,
                "sig": [{"name": h.sigs[i]["name"], "w": h.sigs[i]["width"]} for i in idxs],
                "v": [bin_to_display(vals[h.sigs[i]["id"]], h.sigs[i]["width"]) for i in idxs],
            }
            return out
    return {"fmt": "vcd", "found": False, "expr": expr, "t0_ns": fmt_ns(t0_ns), "t1_ns": fmt_ns(t1_ns)}


def _parse_expr(expr):
    terms = []
    for or_part in re.split(r"\|\|?|\|", expr):
        and_terms = []
        for atom in re.split(r"&&?", or_part):
            atom = atom.strip()
            if not atom:
                continue
            m = re.fullmatch(r"([A-Za-z0-9_.\[\]]+)\s*(==|!=)\s*([0-9a-fA-FxXzZ']+)", atom)
            if not m:
                raise ValueError("unsupported expression atom: %r" % atom)
            and_terms.append((m.group(1), m.group(2), m.group(3)))
        if and_terms:
            terms.append(and_terms)
    if not terms:
        raise ValueError("empty expression")
    return terms


def _eval_expr(terms, h, vals):
    for or_group in terms:
        ok = True
        for sig, op, expect in or_group:
            idx = resolve_vcd_signal(h, sig)
            got = vals.get(h.sigs[idx]["id"])
            matched = _match_value(got, h.sigs[idx]["width"], expect)
            if (op == "==" and not matched) or (op == "!=" and matched):
                ok = False
                break
        if ok:
            return True
    return False


def _match_value(bits, width, expect):
    if bits is None:
        return False
    b = bits.lower()
    e = expect.lower().replace("_", "")
    if width <= 1 or b in ("0", "1", "x", "z"):
        return b[-1:] == e[-1:] and len(e) <= 2
    if any(c not in "01" for c in b):
        # unknown bits: only literal compare
        return b == e
    try:
        val = int(b, 2)
    except ValueError:
        return False
    try:
        if e.startswith("0x"):
            exp = int(e, 16)
        elif re.fullmatch(r"[0-9]+", e):
            exp = int(e, 10)
        elif re.fullmatch(r"[0-9a-f]+", e):
            exp = int(e, 16)
        else:
            return False
    except ValueError:
        return False
    return val == exp


# ---------------------------------------------------------------------------
# FSDB (via Verdi utilities)
# ---------------------------------------------------------------------------
def _run(cmd, timeout=120):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace")[-2000:]
        raise RuntimeError("command failed (%d): %s\n%s" % (p.returncode, " ".join(cmd), err))
    return p


def _fsdb_env():
    env = dict(os.environ)
    if "VERDI_HOME" not in env:
        env["VERDI_HOME"] = "/home/eda/synopsys/verdi"
    env.setdefault("NOVAS_HOME", env["VERDI_HOME"])
    env.setdefault("SNPSLMD_LICENSE_FILE", "27000@localhost.localdomain")
    env.setdefault("LM_LICENSE_FILE", env["SNPSLMD_LICENSE_FILE"])
    return env


def fsdb_signals(path, scope=None, match=None, limit=50):
    p = subprocess.run([FSDBDEBUG, path, "-hier_tree"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120, env=_fsdb_env())
    # fsdbdebug writes its banner to stdout and the actual tree to stderr.
    text = p.stdout.decode("utf-8", "replace") + "\n" + p.stderr.decode("utf-8", "replace")
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("Var:"):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        name = parts[2]
        width = 1
        m = re.search(r"\[(\d+):(\d+)\]$", name)
        if m:
            width = abs(int(m.group(1)) - int(m.group(2))) + 1
            name = name[:m.start()]
        for tok in parts[3:]:
            if tok.startswith("l:") or tok.startswith("r:"):
                pass
        name = canon(name)
        items.append((name, width))
    if scope:
        sc = canon(scope)
        items = [(n, w) for n, w in items if n == sc or n.startswith(sc + ".")]
    if match:
        ml = match.lower()
        items = [(n, w) for n, w in items if ml in n.lower()]
    items.sort()
    total = len(items)
    items = items[:limit]
    return {"fmt": "fsdb", "n": total, "items": ["%s:%d" % (n, w) for n, w in items],
            "truncated": total > len(items)}


def _fsdb_path(sig):
    n = canon(sig)
    return "/" + n.replace(".", "/")


_FSDB_SCALE_CACHE = {}


def _fsdb_scale(path):
    """time unit of one fsdbreport time tick, in ns"""
    if path in _FSDB_SCALE_CACHE:
        return _FSDB_SCALE_CACHE[path]
    try:
        p = subprocess.run([FSDB2VCD, path, "-summary"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=120, env=_fsdb_env())
        text = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
        m = re.search(r"scale unit\s*:\s*1\s*([a-zA-Z]+)", text)
        mult = UNITS_NS.get(m.group(1).lower(), 1.0) if m else 1.0
    except Exception:
        mult = 1.0
    _FSDB_SCALE_CACHE[path] = mult
    return mult


def _fsdb_names_from_header(path, scope=None, limit=None):
    """Get signal list via fsdbdebug (preferred)."""
    return fsdb_signals(path, scope=scope, limit=limit or 1000000)["items"]


def _fsdb_wmap(path):
    info = fsdb_signals(path, limit=1000000)
    wmap = {}
    for it in info["items"]:
        n, w = it.rsplit(":", 1)
        wmap[n] = int(w)
    return wmap


def _resolve_fsdb_sig(sig, wmap):
    n = canon(sig)
    if n in wmap:
        return n
    cands = [k for k in wmap if k.endswith("." + n)]
    if len(cands) == 1:
        return cands[0]
    if not cands:
        raise KeyError("signal not found in FSDB: %s" % sig)
    raise KeyError("ambiguous signal %s, candidates: %s" % (sig, ", ".join(cands[:8])))


def _fsdb_rewrite_expr(expr, wmap):
    def repl(m):
        full = _resolve_fsdb_sig(m.group(1), wmap)
        return "%s%s%s" % (_fsdb_path(full), m.group(2), _fsdb_literal(m.group(3)))
    return re.sub(
        r"(?<![\w.])([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)\s*(==|!=)\s*([0-9a-fA-FxXzZ']+)",
        repl, expr)


def _fsdb_literal(text):
    """fsdbreport uses 'hHEX for hex; bare 0x/hex letters are not accepted."""
    t = text.strip()
    if t.startswith("'"):
        return t
    if t.lower().startswith("0x"):
        return "'h" + t[2:]
    if re.search(r"[a-fA-F]", t):
        return "'h" + t
    return t


def _fsdb_table(path, sigs, t0_ns, t1_ns, step, clock, edge, period_ns, max_rows):
    wmap = _fsdb_wmap(path)
    resolved = [_resolve_fsdb_sig(s, wmap) for s in sigs]
    fpaths = [_fsdb_path(s) for s in resolved]
    with tempfile.TemporaryDirectory(prefix="wdbg_") as td:
        out = os.path.join(td, "q.csv")
        cmd = [FSDBREPORT, path, "-s"] + fpaths + [
            "-bt", "%gns" % t0_ns, "-et", "%gns" % t1_ns,
            "-csv", "-of", "h", "-o", out, "-nolog",
        ]
        if step == "period":
            cmd += ["-period", "%gns" % period_ns]
        elif step == "edge":
            if not clock:
                raise ValueError("--step edge requires --clock")
            cmd += ["-strobe", "%s==%d" % (_fsdb_path(clock), 1 if edge == "pos" else 0)]
        elif step != "transitions":
            raise ValueError("bad step")
        cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=300, env=_fsdb_env())
        if cp.returncode != 0:
            raise RuntimeError("fsdbreport failed: %s" % cp.stderr.decode("utf-8", "replace")[-1000:])
        with open(out, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    if not lines:
        return {"fmt": "fsdb", "step": step, "sig": [], "rows": [], "empty": True}
    header = next(csv.reader([lines[0]]))
    mult = _fsdb_scale(path)
    # For -strobe, fsdbreport puts the strobe signal name in the time-column
    # header, so header[1:] are still exactly the selected signals.
    names = header[1:]
    rows = []
    total = 0
    for line in lines[1:]:
        vals = next(csv.reader([line]))
        if len(vals) < 2:
            continue
        total += 1
        if len(rows) >= max_rows:
            continue
        t = float(vals[0]) * mult
        row = [fmt_ns(t)]
        for v in vals[1:]:
            row.append(v.lower())
        rows.append(row)
    sig_meta = [{"name": s, "w": wmap[s]} for s in resolved]
    res = {"fmt": "fsdb", "step": step, "sig": sig_meta, "rows": rows}
    if clock:
        res["clock"] = canon(clock)
        res["edge"] = edge
    if step == "period":
        res["period_ns"] = fmt_ns(period_ns)
    if total > len(rows):
        res["truncated"] = True
        res["total_rows"] = total
        res["hint"] = "narrow [t0,t1] or raise --max-rows"
    res["t0_ns"] = fmt_ns(t0_ns)
    res["t1_ns"] = fmt_ns(t1_ns)
    return res


def _fsdb_first(path, sigs, expr, t0_ns, t1_ns, equals=None):
    """Find first match using fsdbreport's expression engine."""
    wmap = _fsdb_wmap(path)
    resolved = [_resolve_fsdb_sig(s, wmap) for s in sigs]
    with tempfile.TemporaryDirectory(prefix="wdbg_") as td:
        out = os.path.join(td, "q.csv")
        if expr is None and equals is not None and len(resolved) == 1:
            expr = "%s==%s" % (_fsdb_path(resolved[0]), _fsdb_literal(equals))
        if expr:
            expr = _fsdb_rewrite_expr(expr, wmap)
        cmd = [FSDBREPORT, path, "-s"] + [_fsdb_path(s) for s in resolved] + [
            "-bt", "%gns" % t0_ns, "-et", "%gns" % t1_ns,
            "-csv", "-of", "h", "-exp", expr,
            "-o", out, "-nolog",
        ]
        cp = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=300, env=_fsdb_env())
        if cp.returncode != 0:
            raise RuntimeError("fsdbreport failed: %s" % cp.stderr.decode("utf-8", "replace")[-1000:])
        with open(out, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
    if len(lines) < 2:
        return {"fmt": "fsdb", "found": False, "expr": expr, "t0_ns": fmt_ns(t0_ns), "t1_ns": fmt_ns(t1_ns)}
    header = next(csv.reader([lines[0]]))
    mult = _fsdb_scale(path)
    vals = next(csv.reader([lines[1]]))
    names = header[1:]
    # remove expression/strobe helper columns if they duplicate a selected signal
    keep = []
    for j, nm in enumerate(names):
        keep.append((j, nm))
    # If -strobe, first column may be the strobe/clock signal; keep selected signals in requested order
    data = vals[1:]
    # Try to map requested signal names
    out_vals = []
    for s in resolved:
        cn = canon(s)
        found = None
        for j, nm in enumerate(names):
            if canon(nm) == cn:
                found = data[j] if j < len(data) else None
                break
        out_vals.append(found)
    return {
        "fmt": "fsdb", "found": True, "t_ns": fmt_ns(float(vals[0]) * mult),
        "expr": expr or ("%s==%s" % (resolved[0], equals) if equals is not None else None),
        "sig": [{"name": s, "w": wmap.get(s, 0)} for s in resolved],
        "v": out_vals,
    }


# ---------------------------------------------------------------------------
# top-level commands
# ---------------------------------------------------------------------------
def wave_format(path):
    if path.lower().endswith(".fsdb"):
        return "fsdb"
    if path.lower().endswith(".vcd"):
        return "vcd"
    # sniff first bytes for $date/$timescale
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        if b"$timescale" in head or b"$date" in head or b"$version" in head:
            return "vcd"
    except OSError:
        pass
    raise ValueError("cannot detect waveform format for %s (use .vcd or .fsdb)" % path)


def cmd_signals(args):
    fmt = wave_format(args.wave)
    if fmt == "vcd":
        h = parse_vcd_header(args.wave)
        items = [(s["name"], s["width"]) for s in h.sigs]
        if args.scope:
            sc = canon(args.scope)
            items = [(n, w) for n, w in items if n == sc or n.startswith(sc + ".")]
        if args.match:
            ml = args.match.lower()
            items = [(n, w) for n, w in items if ml in n.lower()]
        items.sort()
        total = len(items)
        items = items[:args.limit]
        return {"fmt": "vcd", "n": total, "items": ["%s:%d" % (n, w) for n, w in items],
                "truncated": total > len(items)}
    else:
        return fsdb_signals(args.wave, scope=args.scope, match=args.match, limit=args.limit)


def cmd_table(args):
    fmt = wave_format(args.wave)
    sigs = expand_signal_arg(args.sig)
    if not sigs:
        raise SystemExit("--sig is required")
    t0_ns = parse_time_ns(args.t0) if args.t0 else 0.0
    t1_ns = parse_time_ns(args.t1) if args.t1 else 0.0
    if args.t1 is None:
        raise SystemExit("--t1 is required for table (keep the window small!)")
    if t1_ns < t0_ns:
        raise SystemExit("--t1 must be >= --t0")
    step = args.step
    clock = canon(args.clock) if args.clock else None
    period_ns = parse_time_ns(args.period) if args.period else None
    if step == "period" and period_ns is None:
        raise SystemExit("--step period requires --period")
    if args.wave.lower().endswith(".fsdb"):
        out = _fsdb_table(args.wave, sigs, t0_ns, t1_ns, step, clock, args.edge,
                          period_ns, args.max_rows)
    else:
        h = parse_vcd_header(args.wave)
        out = _sample_vcd(args.wave, h, sigs, t0_ns, t1_ns, step, clock, args.edge,
                          period_ns, args.max_rows)
    out["wave"] = os.path.basename(args.wave)
    out["t_unit"] = "ns"
    return out


def cmd_first(args):
    fmt = wave_format(args.wave)
    t0_ns = parse_time_ns(args.t0) if args.t0 else 0.0
    t1_ns = parse_time_ns(args.t1) if args.t1 else 0.0
    if args.t1 is None:
        raise SystemExit("--t1 is required (keep the window small!)")
    if args.equals is None and not args.when:
        raise SystemExit("give --equals VAL or --when EXPR")
    sigs = expand_signal_arg(args.sig) if args.sig else []
    if args.when and not sigs:
        # extract signal names from expression
        sigs = sorted(set(re.findall(r"([A-Za-z0-9_.\[\]]+)\s*(?:==|!=)", args.when)))
    if fmt == "fsdb":
        expr = args.when
        if expr is None and len(sigs) == 1:
            expr = "%s==%s" % (sigs[0], args.equals)
        out = _fsdb_first(args.wave, sigs, expr, t0_ns, t1_ns,
                          equals=args.equals if not args.when else None)
    else:
        h = parse_vcd_header(args.wave)
        if args.when:
            expr = args.when
        else:
            if len(sigs) != 1:
                raise SystemExit("--equals requires exactly one --sig; use --when for multi-signal")
            expr = "%s==%s" % (sigs[0], args.equals)
        out = vcd_first(args.wave, h, sigs, expr, t0_ns, t1_ns)
    out["wave"] = os.path.basename(args.wave)
    out["t_unit"] = "ns"
    return out


def build_parser():
    p = argparse.ArgumentParser(description="compact waveform queries for AI debug")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("signals", help="list signals under a scope")
    ps.add_argument("wave")
    ps.add_argument("--scope", default=None)
    ps.add_argument("--match", default=None)
    ps.add_argument("--limit", type=int, default=50)
    ps.set_defaults(func=cmd_signals)

    pt = sub.add_parser("table", help="compact table in a time window")
    pt.add_argument("wave")
    pt.add_argument("--sig", required=True, help="comma-separated signal paths")
    pt.add_argument("--t0", required=True)
    pt.add_argument("--t1", required=True)
    pt.add_argument("--step", choices=["edge", "period", "transitions"], default="transitions")
    pt.add_argument("--clock", default=None)
    pt.add_argument("--edge", choices=["pos", "neg"], default="pos")
    pt.add_argument("--period", default=None)
    pt.add_argument("--max-rows", type=int, default=40)
    pt.set_defaults(func=cmd_table)

    pf = sub.add_parser("first", help="find first time a condition holds")
    pf.add_argument("wave")
    pf.add_argument("--sig", default=None)
    pf.add_argument("--t0", default="0ns")
    pf.add_argument("--t1", required=True)
    pf.add_argument("--equals", default=None)
    pf.add_argument("--when", default=None,
                    help="expression like 'tb.dut.state==3 & tb.dut.out_valid==1'")
    pf.set_defaults(func=cmd_first)
    return p


def main(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    try:
        out = args.func(args)
        print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    except Exception as e:
        print(json.dumps({"error": "%s: %s" % (type(e).__name__, e)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
