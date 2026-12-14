# timing_fail.tcl - riassume i percorsi che non chiudono, raggruppati per blocco.
# Uso (Vivado 2022.2 Tcl Shell, dopo che build.tcl ha finito):
#   cd C:/Users/Riccardo/Documents/Code/libresdr-baremetal-main/fw/hw
#   source scripts/timing_fail.tcl
# Scrive out/timing_fail.txt: per ogni blocco di destinazione, il numero di percorsi negativi
# (su un campione dei 3000 peggiori) e lo slack peggiore, piu' i 15 percorsi peggiori in dettaglio.
set script_dir [file dirname [file normalize [info script]]]
set out_dir [file normalize "$script_dir/../out"]
if {[catch {current_design}]} {
    open_run impl_1
}
set paths [get_timing_paths -max_paths 3000 -nworst 1 -slack_lesser_than 0]
array set worst {}
array set cnt {}
foreach p $paths {
    set ep [get_property ENDPOINT_PIN $p]
    set sp [get_property STARTPOINT_PIN $p]
    set sl [get_property SLACK $p]
    set parts [split $ep "/"]
    set n [expr {[llength $parts] - 1}]
    if {$n > 4} { set n 4 }
    set key [join [lrange $parts 0 [expr {$n - 1}]] "/"]
    set sck [get_property STARTPOINT_CLOCK $p]
    set eck [get_property ENDPOINT_CLOCK $p]
    set key "$key  ($sck -> $eck)"
    if {![info exists cnt($key)]} { set cnt($key) 0; set worst($key) $sl }
    incr cnt($key)
    if {$sl < $worst($key)} { set worst($key) $sl }
}
set fh [open "$out_dir/timing_fail.txt" w]
puts $fh "Percorsi con slack negativo (campione dei peggiori), raggruppati per destinazione:"
puts $fh [format "%-12s %-8s %s" "slack_peggiore" "n" "blocco destinazione (clock partenza -> arrivo)"]
set rows {}
foreach k [array names cnt] { lappend rows [list $worst($k) $cnt($k) $k] }
foreach r [lsort -real -index 0 $rows] {
    puts $fh [format "%-14.3f %-8d %s" [lindex $r 0] [lindex $r 1] [lindex $r 2]]
}
close $fh
report_timing -max_paths 15 -nworst 1 -slack_lesser_than 0 -path_type short -file "$out_dir/timing_fail_paths.txt"
puts "Scritti: $out_dir/timing_fail.txt e $out_dir/timing_fail_paths.txt"
