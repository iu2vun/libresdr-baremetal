# run_ab.tcl - prova A/B: stesso firmware, bitstream e inizializzazione del PS del passo 4.10 (prima di S_AXI_HP0).
# Uso in XSCT (dopo spegnimento e riaccensione):  source C:/Users/Riccardo/Documents/Code/libresdr-baremetal-main/ab/run_ab.tcl
set here [file normalize [file dirname [info script]]]
set bit  "$here/libresdr_base.bit"
set init "$here/ps7_init.tcl"
set elf  [file normalize "$here/../fw/sw/build/lsdr_bringup/Debug/lsdr_bringup.elf"]
foreach f [list $bit $init $elf] { if {![file exists $f]} { error "file mancante: $f" } }
if {[catch {targets}]} { connect }
targets -set -nocase -filter {name =~ "APU*"}
catch {stop}
puts "programmazione FPGA (passo 4.10): $bit"
fpga -file $bit
targets -set -nocase -filter {name =~ "APU*"}
source $init
ps7_init
ps7_post_config
targets -set -nocase -filter {name =~ "*Cortex-A9 MPCore #0*"}
rst -processor
catch {stop}
puts "download: $elf"
dow $elf
con
puts "avviato con bitstream e PS del passo 4.10: controllare la console seriale"
