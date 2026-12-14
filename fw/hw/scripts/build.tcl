# build.tcl — LibreSDR piattaforma base, Vivado 2022.2
#
# Uso (dalla cartella fw/hw):
#   vivado -mode batch -source scripts/build.tcl
#   vivado -mode batch -source scripts/build.tcl -tclargs -noimpl   (solo progetto)
#
# Output in fw/hw/out/:
#   libresdr_base.bit, libresdr_base.xsa (con bitstream, per Vitis)

set script_dir [file dirname [file normalize [info script]]]
set hw_dir     [file normalize "$script_dir/.."]
set proj_dir   "$hw_dir/build"
set out_dir    "$hw_dir/out"
set proj_name  "libresdr_base"
set part       "xc7z020clg400-1"
set bd_name    "system"

set run_impl 1
if {[lsearch -exact $argv "-noimpl"] >= 0} { set run_impl 0 }

if {[version -short] ne "2022.2"} {
    puts "ATTENZIONE: script scritto per Vivado 2022.2, in uso [version -short]"
}

file mkdir $out_dir
create_project -force $proj_name $proj_dir -part $part
set_property target_language Verilog [current_project]

# ---------------------------------------------------------------------------
# Sorgenti
# ---------------------------------------------------------------------------
add_files -norecurse [glob $hw_dir/rtl/*.v]
add_files -norecurse [glob $hw_dir/rtl/*.mem]
add_files -norecurse [glob $hw_dir/rtl/*.vh]
set_property file_type {Verilog Header} [get_files [glob $hw_dir/rtl/*.vh]]
set_property include_dirs [list $hw_dir/rtl] [current_fileset]
add_files -fileset constrs_1 -norecurse $hw_dir/constr/libresdr.xdc

set build_ts [clock format [clock seconds] -format "%y%m%d%H%M"]
set_property verilog_define [list "LSDR_BUILD_TS=32'd$build_ts"] [current_fileset]

# ---------------------------------------------------------------------------
# Block design: PS7 + reset + interconnect verso porta AXI-Lite esterna
# ---------------------------------------------------------------------------
create_bd_design $bd_name

set ps7 [create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7:5.5 sys_ps7]

set_property -dict [list \
    CONFIG.PCW_PACKAGE_NAME                     {clg400} \
    CONFIG.PCW_PRESET_BANK0_VOLTAGE             {LVCMOS 3.3V} \
    CONFIG.PCW_PRESET_BANK1_VOLTAGE             {LVCMOS 2.5V} \
    CONFIG.PCW_CRYSTAL_PERIPHERAL_FREQMHZ       {50} \
    CONFIG.PCW_APU_PERIPHERAL_FREQMHZ           {666.666666} \
    CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ         {100} \
    CONFIG.PCW_EN_CLK0_PORT                     {1} \
    CONFIG.PCW_EN_RST0_PORT                     {1} \
    CONFIG.PCW_USE_S_AXI_HP0                    {1} \
    CONFIG.PCW_S_AXI_HP0_DATA_WIDTH             {64} \
    \
    CONFIG.PCW_QSPI_PERIPHERAL_ENABLE           {1} \
    CONFIG.PCW_QSPI_GRP_SINGLE_SS_ENABLE        {1} \
    CONFIG.PCW_QSPI_GRP_SINGLE_SS_IO            {MIO 1 .. 6} \
    CONFIG.PCW_QSPI_GRP_FBCLK_ENABLE            {0} \
    \
    CONFIG.PCW_UART0_PERIPHERAL_ENABLE          {1} \
    CONFIG.PCW_UART0_UART0_IO                   {MIO 14 .. 15} \
    CONFIG.PCW_UART0_BAUD_RATE                  {115200} \
    \
    CONFIG.PCW_ENET0_PERIPHERAL_ENABLE          {1} \
    CONFIG.PCW_ENET0_ENET0_IO                   {MIO 16 .. 27} \
    CONFIG.PCW_ENET0_GRP_MDIO_ENABLE            {1} \
    CONFIG.PCW_ENET0_GRP_MDIO_IO                {MIO 52 .. 53} \
    CONFIG.PCW_ENET0_PERIPHERAL_FREQMHZ         {1000 Mbps} \
    CONFIG.PCW_ENET0_RESET_ENABLE               {0} \
    \
    CONFIG.PCW_USB0_PERIPHERAL_ENABLE           {1} \
    CONFIG.PCW_USB0_USB0_IO                     {MIO 28 .. 39} \
    CONFIG.PCW_USB0_RESET_ENABLE                {1} \
    CONFIG.PCW_USB0_RESET_IO                    {MIO 47} \
    \
    CONFIG.PCW_SD0_PERIPHERAL_ENABLE            {1} \
    CONFIG.PCW_SD0_SD0_IO                       {MIO 40 .. 45} \
    CONFIG.PCW_SDIO_PERIPHERAL_FREQMHZ          {50} \
    \
    CONFIG.PCW_I2C0_PERIPHERAL_ENABLE           {1} \
    CONFIG.PCW_I2C0_I2C0_IO                     {EMIO} \
    \
    CONFIG.PCW_TTC0_PERIPHERAL_ENABLE           {1} \
    CONFIG.PCW_GPIO_MIO_GPIO_ENABLE             {1} \
    CONFIG.PCW_GPIO_MIO_GPIO_IO                 {MIO} \
    \
    CONFIG.PCW_MIO_9_PULLUP                     {enabled} \
    CONFIG.PCW_MIO_10_PULLUP                    {enabled} \
    CONFIG.PCW_MIO_11_PULLUP                    {enabled} \
    CONFIG.PCW_MIO_12_PULLUP                    {enabled} \
    CONFIG.PCW_MIO_53_PULLUP                    {enabled} \
    \
    CONFIG.PCW_UIPARAM_ACT_DDR_FREQ_MHZ         {525} \
    CONFIG.PCW_UIPARAM_DDR_PARTNO               {Custom} \
    CONFIG.PCW_UIPARAM_DDR_BUS_WIDTH            {32 Bit} \
    CONFIG.PCW_UIPARAM_DDR_DRAM_WIDTH           {16 Bits} \
    CONFIG.PCW_UIPARAM_DDR_DEVICE_CAPACITY      {4096 MBits} \
    CONFIG.PCW_UIPARAM_DDR_SPEED_BIN            {DDR3_1066F} \
    CONFIG.PCW_UIPARAM_DDR_BANK_ADDR_COUNT      {3} \
    CONFIG.PCW_UIPARAM_DDR_ROW_ADDR_COUNT       {15} \
    CONFIG.PCW_UIPARAM_DDR_COL_ADDR_COUNT       {10} \
    CONFIG.PCW_UIPARAM_DDR_CL                   {7} \
    CONFIG.PCW_UIPARAM_DDR_CWL                  {5} \
    CONFIG.PCW_UIPARAM_DDR_T_RCD                {7} \
    CONFIG.PCW_UIPARAM_DDR_T_RP                 {7} \
    CONFIG.PCW_UIPARAM_DDR_T_RC                 {48.91} \
    CONFIG.PCW_UIPARAM_DDR_T_RAS_MIN            {35.0} \
    CONFIG.PCW_UIPARAM_DDR_T_FAW                {40.0} \
    CONFIG.PCW_UIPARAM_DDR_DQS_TO_CLK_DELAY_0   {0.048} \
    CONFIG.PCW_UIPARAM_DDR_DQS_TO_CLK_DELAY_1   {0.050} \
    CONFIG.PCW_UIPARAM_DDR_BOARD_DELAY0         {0.241} \
    CONFIG.PCW_UIPARAM_DDR_BOARD_DELAY1         {0.240} \
    CONFIG.PCW_UIPARAM_DDR_ECC                  {Disabled} \
    CONFIG.PCW_UIPARAM_DDR_TRAIN_WRITE_LEVEL    {1} \
    CONFIG.PCW_UIPARAM_DDR_TRAIN_READ_GATE      {1} \
    CONFIG.PCW_UIPARAM_DDR_TRAIN_DATA_EYE       {1} \
    CONFIG.PCW_UIPARAM_DDR_USE_INTERNAL_VREF    {0} \
] $ps7

make_bd_intf_pins_external [get_bd_intf_pins sys_ps7/DDR]      -name DDR
make_bd_intf_pins_external [get_bd_intf_pins sys_ps7/FIXED_IO] -name FIXED_IO

# I2C0 su EMIO -> pin PL M15/K16
create_bd_intf_port -mode Master -vlnv xilinx.com:interface:iic_rtl:1.0 IIC_EXP
connect_bd_intf_net [get_bd_intf_pins sys_ps7/IIC_0] [get_bd_intf_ports IIC_EXP]

# Reset
set rst [create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 sys_rstgen]
set_property CONFIG.C_EXT_RST_WIDTH 1 $rst
connect_bd_net [get_bd_pins sys_ps7/FCLK_CLK0]     [get_bd_pins sys_rstgen/slowest_sync_clk]
connect_bd_net [get_bd_pins sys_ps7/FCLK_RESET0_N] [get_bd_pins sys_rstgen/ext_reset_in]

# Interconnect GP0 -> AXI-Lite esterna
set ic [create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 axi_ic]
set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {1}] $ic

connect_bd_intf_net [get_bd_intf_pins sys_ps7/M_AXI_GP0] [get_bd_intf_pins axi_ic/S00_AXI]

create_bd_intf_port -mode Master -vlnv xilinx.com:interface:aximm_rtl:1.0 M_AXI_LSDR
set_property -dict [list \
    CONFIG.PROTOCOL     {AXI4LITE} \
    CONFIG.ADDR_WIDTH   {32} \
    CONFIG.DATA_WIDTH   {32} \
    CONFIG.HAS_PROT     {1} \
    CONFIG.FREQ_HZ      {100000000} \
] [get_bd_intf_ports M_AXI_LSDR]
connect_bd_intf_net [get_bd_intf_pins axi_ic/M00_AXI] [get_bd_intf_ports M_AXI_LSDR]

# S_AXI_HP0 (AXI3, 64 bit) esportata: lo streaming del PL scrive nel buffer circolare in DDR
make_bd_intf_pins_external -name S_AXI_DMA [get_bd_intf_pins sys_ps7/S_AXI_HP0]
set_property CONFIG.FREQ_HZ {100000000} [get_bd_intf_ports S_AXI_DMA]

# Clock e reset esportati
create_bd_port -dir O -type clk sys_clk
set_property CONFIG.ASSOCIATED_BUSIF {M_AXI_LSDR:S_AXI_DMA} [get_bd_ports sys_clk]
set_property CONFIG.FREQ_HZ {100000000} [get_bd_ports sys_clk]
create_bd_port -dir O -type rst sys_rstn
set_property CONFIG.POLARITY ACTIVE_LOW [get_bd_ports sys_rstn]

set fclk [get_bd_pins sys_ps7/FCLK_CLK0]
connect_bd_net $fclk \
    [get_bd_pins sys_ps7/M_AXI_GP0_ACLK] \
    [get_bd_pins sys_ps7/S_AXI_HP0_ACLK] \
    [get_bd_pins axi_ic/ACLK] \
    [get_bd_pins axi_ic/S00_ACLK] \
    [get_bd_pins axi_ic/M00_ACLK] \
    [get_bd_ports sys_clk]

connect_bd_net [get_bd_pins sys_rstgen/interconnect_aresetn] [get_bd_pins axi_ic/ARESETN]
connect_bd_net [get_bd_pins sys_rstgen/peripheral_aresetn] \
    [get_bd_pins axi_ic/S00_ARESETN] \
    [get_bd_pins axi_ic/M00_ARESETN] \
    [get_bd_ports sys_rstn]

# Bus registri PL: 0x43C0_0000, 512 KB (registri e memorie di cattura; PL 0.5: niente FFT)
assign_bd_address -offset 0x43C00000 -range 512K \
    -target_address_space [get_bd_addr_spaces sys_ps7/Data] \
    [get_bd_addr_segs M_AXI_LSDR/Reg] -force

# Streaming -> DDR (tutta la DDR vista dalla porta HP0)
assign_bd_address -target_address_space [get_bd_addr_spaces S_AXI_DMA] \
    [get_bd_addr_segs sys_ps7/S_AXI_HP0/HP0_DDR_LOWOCM] -force

validate_bd_design
save_bd_design

set bd_file [get_files $bd_name.bd]
generate_target all $bd_file
make_wrapper -files $bd_file -top
add_files -norecurse [file normalize "$proj_dir/$proj_name.gen/sources_1/bd/$bd_name/hdl/${bd_name}_wrapper.v"]

set_property top lsdr_top [current_fileset]
update_compile_order -fileset sources_1

if {!$run_impl} {
    puts "Progetto creato in $proj_dir (implementazione saltata)"
    return
}

# ---------------------------------------------------------------------------
# Sintesi, implementazione, bitstream, XSA
# ---------------------------------------------------------------------------
launch_runs synth_1 -jobs 8
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {
    error "Sintesi fallita"
}

# Strategia di implementazione orientata al timing: piazzamento esplorativo e phys_opt
# (replica dei segnali ad alto fanout) anche dopo il routing. Allunga i tempi di qualche minuto.
set_property strategy Performance_ExplorePostRoutePhysOpt [get_runs impl_1]
launch_runs impl_1 -to_step write_bitstream -jobs 8
wait_on_run impl_1
if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} {
    error "Implementazione fallita"
}

open_run impl_1
report_timing_summary -file $out_dir/timing_summary.rpt
report_utilization    -file $out_dir/utilization.rpt

set wns [get_property STATS.WNS [get_runs impl_1]]
set whs [get_property STATS.WHS [get_runs impl_1]]
puts "Timing: WNS = $wns ns, WHS = $whs ns"
if {$wns < 0 || $whs < 0} {
    puts "ATTENZIONE: timing non rispettato, vedere out/timing_summary.rpt"
}

file copy -force $proj_dir/$proj_name.runs/impl_1/lsdr_top.bit $out_dir/$proj_name.bit
write_hw_platform -fixed -include_bit -force -file $out_dir/$proj_name.xsa

puts "Fatto: $out_dir/$proj_name.bit, $out_dir/$proj_name.xsa"
