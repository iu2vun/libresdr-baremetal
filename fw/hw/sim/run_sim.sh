#!/bin/sh
# Simulazione di sistema con Icarus Verilog (da eseguire dalla cartella hw/rtl)
cd "$(dirname "$0")/../rtl" || exit 1
iverilog -g2012 -o /tmp/tb_top.vvp ../sim/tb_lsdr_top.v ../sim/xilinx_prims_sim.v ../sim/system_wrapper_sim.v lsdr_*.v && vvp /tmp/tb_top.vvp
