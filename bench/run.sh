#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"
: "${VERDI_HOME:?set VERDI_HOME}"
: "${VCS:=vcs}"
CYCLES=${1:-100000}
PLI_TAB="$VERDI_HOME/share/PLI/VCS/LINUX64/novas.tab"
PLI_LIB="$VERDI_HOME/share/PLI/VCS/LINUX64/pli.a"

rm -rf build
mkdir -p build/vcd build/fsdb build/fsdb_kdb

cd build/vcd
"$VCS" -full64 -sverilog -timescale=1ns/1ps ../../rtl/bench_top.v -o simv > compile.log 2>&1
./simv +CYCLES="$CYCLES" -l sim.log > sim.stdout 2>&1
echo "VCD: $(wc -c < wave.vcd) bytes"

cd ../fsdb
"$VCS" -full64 -sverilog -timescale=1ns/1ps +define+USE_FSDB \
  -P "$PLI_TAB" "$PLI_LIB" ../../rtl/bench_top.v -o simv > compile.log 2>&1
./simv +CYCLES="$CYCLES" -l sim.log > sim.stdout 2>&1
echo "FSDB: $(wc -c < wave.fsdb) bytes"

cd ../fsdb_kdb
"$VCS" -full64 -sverilog -timescale=1ns/1ps -lca -debug_access+all -kdb \
  +define+USE_FSDB -P "$PLI_TAB" "$PLI_LIB" \
  ../../rtl/bench_top.v -o simv > compile.log 2>&1
./simv +CYCLES="$CYCLES" -l sim.log > sim.stdout 2>&1
echo "FSDB+KDB: $(wc -c < wave.fsdb) bytes"
