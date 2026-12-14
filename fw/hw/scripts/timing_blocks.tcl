# timing_blocks.tcl - percorso peggiore (completo) per ciascun blocco che non chiude.
# Uso: nella stessa Tcl Shell dove hai gia' lanciato build.tcl (design in memoria):
#   cd C:/Users/Riccardo/Documents/Code/libresdr-baremetal-main/fw/hw
#   source scripts/timing_blocks.tcl
# Scrive out/timing_blocks.txt
set script_dir [file dirname [file normalize [info script]]]
set out_dir [file normalize "$script_dir/../out"]
if {[catch {current_design}]} { open_run impl_1 }
set f "$out_dir/timing_blocks.txt"
file delete -force $f
set pats {
    i_dsp/i_ddc/i_fir/chi/*
    i_dsp/i_ddc/i_fir/chq/*
    i_dsp/i_ddc/i_cic/i_ci/*
    i_dsp/i_ddc/i_cic/i_cq/*
    i_dsp/i_ddc/i_cic/cnt_reg*
    i_dsp/cap_mem_reg*
    i_adif/cap_mem_reg*
    i_adif/cap_left_reg*
    i_adif/i_rx/pn2_cnt_reg*
    i_dsp/i_ddc/i_mix/out_i_reg*
    i_dsp/fir_data_reg*
}
foreach p $pats {
    set cells [get_cells -quiet -hierarchical -filter "NAME =~ $p"]
    if {[llength $cells] == 0} { puts "nessuna cella: $p"; continue }
    set fh [open $f a]; puts $fh "\n\n######## $p ########"; close $fh
    report_timing -to $cells -max_paths 1 -nworst 1 -path_type full -file $f -append
}
puts "Scritto: $f"
