#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE"
: "${VERDI_HOME:?set VERDI_HOME}"
: "${VCS:=vcs}"
MODE=${1:-all}
PLI_TAB="$VERDI_HOME/share/PLI/VCS/LINUX64/novas.tab"
PLI_LIB="$VERDI_HOME/share/PLI/VCS/LINUX64/pli.a"
run_x() {
  mkdir -p x_build && cd x_build
  "$VCS" -full64 -sverilog -timescale=1ns/1ps \
    -P "$PLI_TAB" "$PLI_LIB" ../x_dut.sv ../x_tb.sv -o simv
  ./simv -l sim.log | tee sim.stdout
  cp x_wave.fsdb ../x_wave.fsdb
  cd ..
}
run_fsm() {
  mkdir -p fsm_build && cd fsm_build
  "$VCS" -full64 -sverilog -timescale=1ns/1ps \
    -P "$PLI_TAB" "$PLI_LIB" ../fsm_test.sv ../fsm_tb.sv -o simv
  ./simv -l sim_short.log | tee sim_short.stdout
  cp fsm_wave.fsdb ../fsm_wave.fsdb
  "$VCS" -full64 -sverilog -timescale=1ns/1ps \
    -P "$PLI_TAB" "$PLI_LIB" ../fsm_test.sv ../fsm_tb_long.sv -o simv
  ./simv -l sim_long.log | tee sim_long.stdout
  cp fsm_long.fsdb ../fsm_long.fsdb
  cd ..
}
case "$MODE" in
  x) run_x ;;
  fsm) run_fsm ;;
  all) run_x; run_fsm ;;
  *) echo "usage: $0 x|fsm|all" >&2; exit 2 ;;
esac
