# run_bringup.tcl — carica bitstream + lsdr_bringup.elf via JTAG senza reset di sistema.
# Funziona anche con il firmware Pluto in esecuzione dalla QSPI.
#
# Uso in XSCT:   source D:/lsdr/fw/sw/scripts/run_bringup.tcl

set root [file normalize [file join [file dirname [info script]] ..]]
set hw   [file normalize [file join $root .. hw]]

set bit  "$hw/out/libresdr_base.bit"
set init "$root/ws/lsdr_bringup/_ide/psinit/ps7_init.tcl"
set elf  "$root/ws/lsdr_bringup/Debug/lsdr_bringup.elf"

foreach f [list $bit $init $elf] {
    if {![file exists $f]} { error "file mancante: $f" }
}

if {[catch {targets}]} { connect }

# 1. ferma entrambi i core (Linux/U-Boot dalla QSPI)
targets -set -nocase -filter {name =~ "APU*"}
catch {stop}

# 2. programma la PL
puts "programmazione FPGA: $bit"
fpga -file $bit

# 3. inizializza PS (clock, DDR, MIO) e abilita i level shifter PS<->PL
targets -set -nocase -filter {name =~ "APU*"}
source $init
ps7_init
ps7_post_config

# 4. reset del solo core 0 (MMU e cache spente), caricamento ed esecuzione
targets -set -nocase -filter {name =~ "*Cortex-A9 MPCore #0*"}
rst -processor
catch {stop}
puts "download: $elf"
dow $elf
con
puts "lsdr_bringup avviato: controllare la console seriale (COM7, 115200 8N1)"
