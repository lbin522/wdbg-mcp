#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"
: "${VERDI_HOME:?set VERDI_HOME}"
: "${VCS:=vcs}"
: "${PYTHON:=python3}"
mkdir -p build
cd build
"$VCS" -full64 -sverilog -timescale=1ns/1ps \
  +define+INJECT_BUG+USE_FSDB \
  -P "$VERDI_HOME/share/PLI/VCS/LINUX64/novas.tab" \
  "$VERDI_HOME/share/PLI/VCS/LINUX64/pli.a" \
  ../bench_bug.v -o simv
./simv +CYCLES=5000 -l sim.log | tee sim.stdout
