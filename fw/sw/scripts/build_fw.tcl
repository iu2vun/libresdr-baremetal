# build_fw.tcl - crea piattaforma + applicazione Vitis 2022.2 dall'XSA e compila il firmware.
# Uso (dalla shell, con xenv.ps1 caricato):  xsct fw/sw/scripts/build_fw.tcl
# Workspace generato in fw/sw/build (ignorato da git). ELF: fw/sw/build/lsdr_bringup/Debug/lsdr_bringup.elf
set root [file normalize [file join [file dirname [info script]] ..]]
set xsa  [file normalize [file join $root .. hw out libresdr_base.xsa]]
set src  "$root/ws/lsdr_bringup/src"
set wsd  "$root/build"

if {![file exists $xsa]} { error "XSA mancante: $xsa (prima la sintesi PL)" }
file delete -force $wsd
file mkdir $wsd
setws $wsd

platform create -name lsdr_platform -hw $xsa -proc ps7_cortexa9_0 -os standalone
platform generate

app create -name lsdr_bringup -platform lsdr_platform -domain standalone_domain -template {Empty Application(C)}
importsources -name lsdr_bringup -path $src
app config -name lsdr_bringup -add compiler-misc {-include inttypes.h}
app build -name lsdr_bringup

set elf "$wsd/lsdr_bringup/Debug/lsdr_bringup.elf"
if {![file exists $elf]} { error "compilazione fallita: $elf non creato" }
puts "FATTO: $elf ([file size $elf] byte)"
