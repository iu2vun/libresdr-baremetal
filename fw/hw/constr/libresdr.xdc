# libresdr.xdc — LibreSDR (ZynqSDR rev5), piattaforma base
# Bank 34 = 2,5 V | Bank 35 = 3,3 V | Bank 13 = 2,5 V
# DDR e MIO sono gestiti dall'IP processing_system7.

# ---------------------------------------------------------------------------
# AD9363 — controllo (bank 34 / 13, LVCMOS25)
# ---------------------------------------------------------------------------
set_property -dict {PACKAGE_PIN N17 IOSTANDARD LVCMOS25} [get_ports ad_resetb]
set_property -dict {PACKAGE_PIN R18 IOSTANDARD LVCMOS25} [get_ports ad_enable]
set_property -dict {PACKAGE_PIN P14 IOSTANDARD LVCMOS25} [get_ports ad_txnrx]
set_property -dict {PACKAGE_PIN P16 IOSTANDARD LVCMOS25} [get_ports ad_en_agc]
set_property -dict {PACKAGE_PIN U20 IOSTANDARD LVCMOS25} [get_ports ad_sync_in]

set_property -dict {PACKAGE_PIN T10 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_in[0]}]
set_property -dict {PACKAGE_PIN Y11 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_in[1]}]
set_property -dict {PACKAGE_PIN V10 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_in[2]}]
set_property -dict {PACKAGE_PIN U9  IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_in[3]}]

set_property -dict {PACKAGE_PIN T11 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[0]}]
set_property -dict {PACKAGE_PIN T14 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[1]}]
set_property -dict {PACKAGE_PIN T15 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[2]}]
set_property -dict {PACKAGE_PIN T17 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[3]}]
set_property -dict {PACKAGE_PIN T19 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[4]}]
set_property -dict {PACKAGE_PIN T20 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[5]}]
set_property -dict {PACKAGE_PIN U13 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[6]}]
set_property -dict {PACKAGE_PIN V13 IOSTANDARD LVCMOS25} [get_ports {ad_ctrl_out[7]}]

# AD9363 — SPI
set_property -dict {PACKAGE_PIN P18 IOSTANDARD LVCMOS25 PULLTYPE PULLUP} [get_ports ad_spi_enb]
set_property -dict {PACKAGE_PIN R14 IOSTANDARD LVCMOS25} [get_ports ad_spi_clk]
set_property -dict {PACKAGE_PIN P15 IOSTANDARD LVCMOS25} [get_ports ad_spi_di]
set_property -dict {PACKAGE_PIN R19 IOSTANDARD LVCMOS25} [get_ports ad_spi_do]

# AD9363 — interfaccia dati LVDS (bank 34, LVDS_25, terminazione interna in RX)
set_property -dict {PACKAGE_PIN N20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports rx_clk_in_p]
set_property -dict {PACKAGE_PIN P20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports rx_clk_in_n]
set_property -dict {PACKAGE_PIN U18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports rx_frame_in_p]
set_property -dict {PACKAGE_PIN U19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports rx_frame_in_n]
set_property -dict {PACKAGE_PIN Y18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[0]}]
set_property -dict {PACKAGE_PIN Y19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[0]}]
set_property -dict {PACKAGE_PIN V17 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[1]}]
set_property -dict {PACKAGE_PIN V18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[1]}]
set_property -dict {PACKAGE_PIN V20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[2]}]
set_property -dict {PACKAGE_PIN W20 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[2]}]
set_property -dict {PACKAGE_PIN R16 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[3]}]
set_property -dict {PACKAGE_PIN R17 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[3]}]
set_property -dict {PACKAGE_PIN W18 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[4]}]
set_property -dict {PACKAGE_PIN W19 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[4]}]
set_property -dict {PACKAGE_PIN V16 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_p[5]}]
set_property -dict {PACKAGE_PIN W16 IOSTANDARD LVDS_25 DIFF_TERM TRUE} [get_ports {rx_data_in_n[5]}]

set_property -dict {PACKAGE_PIN N18 IOSTANDARD LVDS_25} [get_ports tx_clk_out_p]
set_property -dict {PACKAGE_PIN P19 IOSTANDARD LVDS_25} [get_ports tx_clk_out_n]
set_property -dict {PACKAGE_PIN Y16 IOSTANDARD LVDS_25} [get_ports tx_frame_out_p]
set_property -dict {PACKAGE_PIN Y17 IOSTANDARD LVDS_25} [get_ports tx_frame_out_n]
set_property -dict {PACKAGE_PIN W14 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[0]}]
set_property -dict {PACKAGE_PIN Y14 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[0]}]
set_property -dict {PACKAGE_PIN T12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[1]}]
set_property -dict {PACKAGE_PIN U12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[1]}]
set_property -dict {PACKAGE_PIN U14 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[2]}]
set_property -dict {PACKAGE_PIN U15 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[2]}]
set_property -dict {PACKAGE_PIN T16 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[3]}]
set_property -dict {PACKAGE_PIN U17 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[3]}]
set_property -dict {PACKAGE_PIN V12 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[4]}]
set_property -dict {PACKAGE_PIN W13 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[4]}]
set_property -dict {PACKAGE_PIN V15 IOSTANDARD LVDS_25} [get_ports {tx_data_out_p[5]}]
set_property -dict {PACKAGE_PIN W15 IOSTANDARD LVDS_25} [get_ports {tx_data_out_n[5]}]

# ---------------------------------------------------------------------------
# Clock e riferimenti (bank 35, LVCMOS33)
# ---------------------------------------------------------------------------
set_property -dict {PACKAGE_PIN H16 IOSTANDARD LVCMOS33} [get_ports clk40_in]
set_property -dict {PACKAGE_PIN K17 IOSTANDARD LVCMOS33} [get_ports clk10_in]
set_property -dict {PACKAGE_PIN K18 IOSTANDARD LVCMOS33} [get_ports pps_in]

# DAC5311 tuning VCTCXO
set_property -dict {PACKAGE_PIN H18 IOSTANDARD LVCMOS33} [get_ports dac_csn]
set_property -dict {PACKAGE_PIN F19 IOSTANDARD LVCMOS33} [get_ports dac_sclk]
set_property -dict {PACKAGE_PIN F20 IOSTANDARD LVCMOS33} [get_ports dac_sdi]

# LED
set_property -dict {PACKAGE_PIN J20 IOSTANDARD LVCMOS33} [get_ports {pl_led[0]}]
set_property -dict {PACKAGE_PIN H20 IOSTANDARD LVCMOS33} [get_ports {pl_led[1]}]

# EXT_GPIO (connettore CN1)
set_property -dict {PACKAGE_PIN G15 IOSTANDARD LVCMOS33} [get_ports {ext_gpio[0]}]
set_property -dict {PACKAGE_PIN K14 IOSTANDARD LVCMOS33} [get_ports {ext_gpio[1]}]
set_property -dict {PACKAGE_PIN J14 IOSTANDARD LVCMOS33} [get_ports {ext_gpio[2]}]
set_property -dict {PACKAGE_PIN N15 IOSTANDARD LVCMOS33} [get_ports {ext_gpio[3]}]

# I2C EXP (pull-up esterni 4,7 k)
set_property -dict {PACKAGE_PIN M15 IOSTANDARD LVCMOS33} [get_ports exp_scl]
set_property -dict {PACKAGE_PIN K16 IOSTANDARD LVCMOS33} [get_ports exp_sda]

# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------
create_clock -name clk40 -period 25.000  [get_ports clk40_in]
create_clock -name clk10 -period 100.000 [get_ports clk10_in]

# DATA_CLK AD9363: 122.88 MHz massimo. Catena a un canale (1R1T, DATA_CLK = 2 x fs) fino a 61.44 MS/s;
# il 2R2T (DATA_CLK = 4 x fs) resta possibile solo fino a 30.72 MS/s. (Prima: 245.76 MHz, 2R2T a 61.44 MS/s.)
create_clock -name l_clk -period 8.138 [get_ports rx_clk_in_p]

# Clock del calcolo FFT: l_clk / 2 dal BUFGCE in lsdr_fft, abilitato a cicli alterni (fronti 1, 3, 5... di
# l_clk). Gli attraversamenti l_clk <-> l_fclk sono sincroni e analizzati normalmente.
create_generated_clock -name l_fclk -source [get_pins i_dsp/i_fft/i_fclk_buf/I] -edges {1 2 5} \
    [get_pins i_dsp/i_fft/i_fclk_buf/O]

# Attraversamenti l_clk <-> AXI: contatori Gray, toggle, configurazione quasi statica,
# memoria di cattura a doppio clock
set_max_delay -datapath_only -from [get_clocks l_clk]      -to [get_clocks clk_fpga_0] 4.000
set_max_delay -datapath_only -from [get_clocks clk_fpga_0] -to [get_clocks l_clk]      4.000
set_max_delay -datapath_only -from [get_clocks l_fclk]     -to [get_clocks clk_fpga_0] 4.000
set_max_delay -datapath_only -from [get_clocks clk_fpga_0] -to [get_clocks l_fclk]     4.000

# Contatori Gray e registro periodo PPS -> dominio AXI (clk_fpga_0)
set_max_delay -datapath_only -from [get_clocks clk40] -to [get_clocks clk_fpga_0] 10.000
set_max_delay -datapath_only -from [get_clocks clk10] -to [get_clocks clk_fpga_0] 10.000

# I/O lenti / asincroni: nessun requisito di timing sul pad
set_false_path -from [get_ports {pps_in ad_ctrl_out[*] ext_gpio[*] ad_spi_do}]
set_false_path -to   [get_ports {ad_resetb ad_enable ad_txnrx ad_en_agc ad_sync_in ad_ctrl_in[*]}]
set_false_path -to   [get_ports {ad_spi_enb ad_spi_clk ad_spi_di dac_csn dac_sclk dac_sdi pl_led[*] ext_gpio[*]}]

# ---------------------------------------------------------------------------
# Bitstream
# ---------------------------------------------------------------------------
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]
