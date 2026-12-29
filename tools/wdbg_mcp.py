#!/usr/bin/env python3
"""
Minimal MCP stdio server exposing wdbg's compact waveform queries.

No third-party packages: JSON-RPC 2.0 over newline-delimited stdio.
Register it in an MCP client with:
  command: python3   # >= 3.10
  args:    ["/abs/path/to/wdbg-mcp/tools/wdbg_mcp.py"]

Optional env:
  VERDI_HOME=/path/to/verdi
  WDBG_ROOTS=/path/to/design:/path/to/sim   # restrict readable waveform paths
  WDBG_SESSION_MAX=4                        # persistent Verdi sessions
  WDBG_SESSION_IDLE=1800                    # seconds
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wdbg  # noqa: E402
import verdi_batch  # noqa: E402
import verdi_session  # noqa: E402

PROTOCOL = "2024-11-05"

TOOLS = [
    {
        "name": "wave_signals",
        "description": "List signals matching a scope/pattern. Returns compact 'path:width' strings and a truncation flag. Use this before querying to avoid guessing names.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wave": {"type": "string", "description": "VCD or FSDB path"},
                "scope": {"type": "string", "description": "e.g. tb.dut or /tb/dut"},
                "match": {"type": "string", "description": "case-insensitive substring"},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200},
            },
            "required": ["wave"],
        },
    },
    {
        "name": "wave_table",
        "description": "Sample selected signals in a small time window. Returns compact JSON rows [t_ns, v1, ...] with hex buses. Prefer --step edge with a clock and a window <= 100 cycles. Never returns a whole dump; truncated=true means narrow the window or raise max_rows.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wave": {"type": "string"},
                "signals": {"type": "array", "items": {"type": "string"},
                            "description": "exact paths, e.g. ['tb.dut.state','tb.dut.out_valid']"},
                "t0": {"type": "string", "description": "e.g. 1000ns"},
                "t1": {"type": "string", "description": "e.g. 1100ns; keep windows small"},
                "step": {"type": "string", "enum": ["edge", "period", "transitions"],
                         "default": "transitions"},
                "clock": {"type": "string", "description": "required for step=edge"},
                "edge": {"type": "string", "enum": ["pos", "neg"], "default": "pos"},
                "period": {"type": "string", "description": "required for step=period, e.g. 10ns"},
                "max_rows": {"type": "integer", "default": 40, "minimum": 1, "maximum": 500},
            },
            "required": ["wave", "signals", "t0", "t1"],
        },
    },
    {
        "name": "wave_first",
        "description": "Find the first time in a window where a condition becomes true. Use equals for one signal, or when with simple 'sig==val & sig2!=val' expressions. Returns time + values; this is the cheapest way to locate an event.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "wave": {"type": "string"},
                "signal": {"type": "string"},
                "equals": {"type": "string"},
                "when": {"type": "string", "description": "e.g. 'tb.dut.state==3 & tb.dut.out_valid==1'"},
                "t0": {"type": "string", "default": "0ns"},
                "t1": {"type": "string", "description": "end of search window"},
            },
            "required": ["wave", "t1"],
        },
    },
    {
        "name": "verdi_driver",
        "description": "Static driver candidate(s) via Verdi nTrace Tcl (headless verdi -batch). Returns the first traced driver's scope/file/line. It may be a reset/init site; cross-check with verdi_active or verdi_source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string", "description": "fully hierarchical signal, e.g. tb.dut.crc"},
                "top": {"type": "string", "description": "top module/instance"},
                "filelist": {"type": "string", "description": "design filelist (or provide design[])"},
                "design": {"type": "array", "items": {"type": "string"}, "description": "source files"},
                "fsdb": {"type": "string", "description": "optional FSDB; not required for static driver"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["signal", "top"],
        },
    },
    {
        "name": "verdi_active",
        "description": "Time-specific active/real driver via Verdi srcActiveTrace (headless batch): creates an nTrace scope window, sets cursor time, returns scope/file/line. Requires fsdb and time (e.g. 470ns).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string"},
                "time": {"type": "string", "description": "e.g. 470ns"},
                "fsdb": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "scope": {"type": "string", "description": "optional nTrace window scope (default parent of signal)"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["signal", "time", "fsdb", "top"],
        },
    },
    {
        "name": "verdi_load",
        "description": "Load trace via Verdi srcTraceLoad (headless batch). Returns the first load location scope/file/line. Result can depend on window/scope; use with verdi_active/verdi_connect.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "fsdb": {"type": "string"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["signal", "top"],
        },
    },
    {
        "name": "verdi_source",
        "description": "Source definition/context via Verdi srcGetFileName + srcGetDefLine (headless batch), plus short lines around the definition. Use verdi_driver/verdi_active for the active assignment line.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "fsdb": {"type": "string"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
                "context": {"type": "integer", "default": 8, "minimum": 0, "maximum": 50},
            },
            "required": ["signal", "top"],
        },
    },
    {
        "name": "verdi_connect",
        "description": "Connected signal list via Verdi srcGetConnectedSignalList (headless batch), e.g. equivalence/load connectivity around a signal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "fsdb": {"type": "string"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["signal", "top"],
        },
    },
    {
        "name": "verdi_temporal",
        "description": "Generate a Temporal Flow View via tfgBehaviorAnalysis + tfgGenerate and print PostScript (headless batch). Returns ok/win/ps path; output is a visual graph, not compact text. Use verdi_active for a time-specific driver line.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "scope for behavior analysis, e.g. tb.dut"},
                "ref": {"type": "string", "description": "signal#time in FSDB ticks, e.g. tb.dut.crc#470000"},
                "fsdb": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "out": {"type": "string", "description": "PostScript output base path (optional)"},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["scope", "ref", "fsdb", "top"],
        },
    },
    {
        "name": "verdi_fsm",
        "description": "List FSM instances via NPI netlist (npiNlFSMInst) and optionally generate an nState report with fsmAnalyzeFSM. Call without instance first; pass the returned exact instance name with fsdb to get the report.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "fsdb": {"type": "string"},
                "instance": {"type": "string", "description": "exact FSM instance from list; requires fsdb"},
                "out": {"type": "string", "description": "optional report path"},
                "max_chars": {"type": "integer", "default": 4000, "minimum": 200, "maximum": 20000},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["top"],
        },
    },
    {
        "name": "verdi_trx",
        "description": "Trace an X value back to its root cause via Temporal Flow View tfgTrX (headless batch): runs tfgSetupTFV + tfgBehaviorAnalysis + tfgTrX -batchOutput. Returns root cause list and trace path (compact text, not a graph). Requires fsdb and time (e.g. 25ns).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "signal": {"type": "string", "description": "full hierarchical signal with X, e.g. x_tb.dut.dout"},
                "time": {"type": "string", "description": "time where the signal is X, e.g. 25ns"},
                "fsdb": {"type": "string"},
                "top": {"type": "string"},
                "filelist": {"type": "string"},
                "design": {"type": "array", "items": {"type": "string"}},
                "scope": {"type": "string", "description": "working scope for behavior analysis (default parent of signal)"},
                "out": {"type": "string", "description": "optional traceX .rst path"},
                "cause_cnt": {"type": "integer", "default": 1, "minimum": 0, "maximum": 64},
                "max_lev": {"type": "integer", "minimum": 1, "description": "optional max trace level guard"},
                "show_trace_path": {"type": "boolean", "default": True},
                "no_bbox": {"type": "boolean", "default": True},
                "trace_non_trig_x": {"type": "boolean", "default": False},
                "vc_only": {"type": "boolean", "default": False},
                "snap_vc": {"type": "boolean", "default": False},
                "lang": {"type": "string", "enum": ["verilog", "sv"], "default": "verilog"},
            },
            "required": ["signal", "time", "fsdb", "top"],
        },
    },
]


def _check_roots(wave):
    roots = os.environ.get("WDBG_ROOTS")
    if not roots:
        return
    rp = os.path.realpath(wave)
    allowed = [os.path.realpath(r) for r in roots.split(":") if r]
    if not any(rp == a or rp.startswith(a + os.sep) for a in allowed):
        raise ValueError("wave path outside WDBG_ROOTS: %s" % wave)


def _verdi_ns(a, **extra):
    design = a.get("design")
    if isinstance(design, str):
        design = [design]
    ns = argparse.Namespace(
        top=a.get("top"), filelist=a.get("filelist"), design=design,
        fsdb=a.get("fsdb"), lang=a.get("lang", "verilog"), _use_session=True,
    )
    for k, v in extra.items():
        setattr(ns, k, v)
    return ns


def _check_verdi_paths(a):
    for key in ("fsdb", "filelist", "out"):
        if a.get(key):
            _check_roots(a[key])
    for p in a.get("design") or []:
        _check_roots(p)


def call_tool(name, a):
    if name == "wave_signals":
        _check_roots(a["wave"])
        ns = argparse.Namespace(wave=a["wave"], scope=a.get("scope"),
                                match=a.get("match"), limit=int(a.get("limit", 30)))
        return wdbg.cmd_signals(ns)
    if name == "wave_table":
        _check_roots(a["wave"])
        ns = argparse.Namespace(
            wave=a["wave"],
            sig=",".join(a["signals"]) if isinstance(a["signals"], list) else a["signals"],
            t0=a["t0"], t1=a["t1"], step=a.get("step", "transitions"),
            clock=a.get("clock"), edge=a.get("edge", "pos"),
            period=a.get("period"), max_rows=int(a.get("max_rows", 40)))
        return wdbg.cmd_table(ns)
    if name == "wave_first":
        _check_roots(a["wave"])
        ns = argparse.Namespace(
            wave=a["wave"], sig=a.get("signal"), t0=a.get("t0", "0ns"), t1=a["t1"],
            equals=a.get("equals"), when=a.get("when"))
        return wdbg.cmd_first(ns)
    if name == "verdi_driver":
        _check_verdi_paths(a)
        return verdi_batch.run_driver(_verdi_ns(a, signal=a["signal"]))
    if name == "verdi_active":
        _check_verdi_paths(a)
        return verdi_batch.run_active(_verdi_ns(
            a, signal=a["signal"], time=a["time"], scope=a.get("scope")))
    if name == "verdi_load":
        _check_verdi_paths(a)
        return verdi_batch.run_load(_verdi_ns(a, signal=a["signal"]))
    if name == "verdi_source":
        _check_verdi_paths(a)
        return verdi_batch.run_source(_verdi_ns(
            a, signal=a["signal"], context=int(a.get("context", 8))))
    if name == "verdi_connect":
        _check_verdi_paths(a)
        return verdi_batch.run_connect(_verdi_ns(a, signal=a["signal"]))
    if name == "verdi_temporal":
        _check_verdi_paths(a)
        return verdi_batch.run_temporal(_verdi_ns(
            a, scope=a["scope"], ref=a["ref"], out=a.get("out")))
    if name == "verdi_fsm":
        _check_verdi_paths(a)
        return verdi_batch.run_fsm(_verdi_ns(
            a, instance=a.get("instance"), out=a.get("out"),
            max_chars=int(a.get("max_chars", 4000))))
    if name == "verdi_trx":
        _check_verdi_paths(a)
        return verdi_batch.run_trx(_verdi_ns(
            a, signal=a["signal"], time=a["time"], scope=a.get("scope"),
            out=a.get("out"), cause_cnt=int(a.get("cause_cnt", 1)),
            max_lev=a.get("max_lev"),
            show_trace_path=bool(a.get("show_trace_path", True)),
            no_bbox=bool(a.get("no_bbox", True)),
            trace_non_trig_x=bool(a.get("trace_non_trig_x", False)),
            vc_only=bool(a.get("vc_only", False)),
            snap_vc=bool(a.get("snap_vc", False))))
    raise ValueError("unknown tool: %s" % name)


def reply(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def handle(req):
    rid = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion", PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "wdbg", "version": "0.1.0"},
        }}
    if method == "notifications/initialized" or rid is None:
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        try:
            res = call_tool(name, params.get("arguments") or {})
            text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False}}
        except Exception as e:
            text = json.dumps({"error": "%s: %s" % (type(e).__name__, e)}, ensure_ascii=False)
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": "method not found: %s" % method}}


def main():
    def _cleanup(signum, frame):
        try:
            verdi_session.close_all()
        finally:
            raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _cleanup)
        signal.signal(signal.SIGINT, _cleanup)
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            print("bad json: %s" % e, file=sys.stderr)
            continue
        resp = handle(req)
        if resp is not None:
            reply(resp)


if __name__ == "__main__":
    main()
