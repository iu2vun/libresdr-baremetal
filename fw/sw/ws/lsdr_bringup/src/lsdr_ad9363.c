/*
 * lsdr_ad9363.c — AD9363 su LibreSDR tramite il driver ADI no-OS.
 *
 * Parametri di inizializzazione derivati dall'esempio no-OS ad9361 e dal
 * device tree del firmware LibreSDR (LVDS, FDD, porte A bilanciate,
 * riferimento 40 MHz esterno). Dal firmware 0.14 catena a un canale: 1R1T (RX1, TX1),
 * DATA_CLK = 2 x fs; il PL (ADIF CTRL[0]) viene messo in 1R1T insieme al chip.
 */
#include <errno.h>
#include <stdbool.h>
#include "lsdr_ad9363.h"
#include "lsdr_noos_plat.h"
#include "ad9361_api.h"
#include "lsdr_adif.h"

static struct ad9361_rf_phy *phy;
static int phy_extended;

static AD9361_InitParam init_param = {
	/* Device selection */
	.dev_sel = ID_AD9363A,	/* sovrascritto da lsdr_ad9363_init() */
	/* Reference Clock */
	.reference_clk_rate = 40000000UL,
	/* Base Configuration */
	.two_rx_two_tx_mode_enable = 0,	/* 1R1T: un solo canale RX e TX */
	.one_rx_one_tx_mode_use_rx_num = 1,
	.one_rx_one_tx_mode_use_tx_num = 1,
	.frequency_division_duplex_mode_enable = 1,
	.frequency_division_duplex_independent_mode_enable = 0,
	.tdd_use_dual_synth_mode_enable = 0,
	.tdd_skip_vco_cal_enable = 0,
	.tx_fastlock_delay_ns = 0,
	.rx_fastlock_delay_ns = 0,
	.rx_fastlock_pincontrol_enable = 0,
	.tx_fastlock_pincontrol_enable = 0,
	.external_rx_lo_enable = 0,
	.external_tx_lo_enable = 0,
	.dc_offset_tracking_update_event_mask = 5,
	.dc_offset_attenuation_high_range = 6,
	.dc_offset_attenuation_low_range = 5,
	.dc_offset_count_high_range = 0x28,
	.dc_offset_count_low_range = 0x32,
	.split_gain_table_mode_enable = 0,
	.trx_synthesizer_target_fref_overwrite_hz = MAX_SYNTH_FREF,
	.qec_tracking_slow_mode_enable = 0,
	/* ENSM Control */
	.ensm_enable_pin_pulse_mode_enable = 0,
	.ensm_enable_txnrx_control_enable = 0,
	/* LO Control */
	.rx_synthesizer_frequency_hz = 2400000000UL,
	.tx_synthesizer_frequency_hz = 2450000000UL,
	.tx_lo_powerdown_managed_enable = 1,
	/* Rate & BW Control */
	.rx_path_clock_frequencies = {983040000, 245760000, 122880000, 61440000, 30720000, 30720000},
	.tx_path_clock_frequencies = {983040000, 122880000, 122880000, 61440000, 30720000, 30720000},
	.rf_rx_bandwidth_hz = 18000000,
	.rf_tx_bandwidth_hz = 18000000,
	/* RF Port Control */
	.rx_rf_port_input_select = 0,
	.tx_rf_port_input_select = 0,
	/* TX Attenuation Control */
	.tx_attenuation_mdB = 89750,	/* TX al minimo all'avvio */
	.update_tx_gain_in_alert_enable = 0,
	/* Reference Clock Control */
	.xo_disable_use_ext_refclk_enable = 1,	/* 40 MHz da VCTCXO esterno su XTALP */
	.dcxo_coarse_and_fine_tune = {8, 5920},
	.clk_output_mode_select = CLKOUT_DISABLE,
	/* Gain Control */
	.gc_rx1_mode = RF_GAIN_MGC,
	.gc_rx2_mode = RF_GAIN_MGC,
	.gc_adc_large_overload_thresh = 58,
	.gc_adc_ovr_sample_size = 4,
	.gc_adc_small_overload_thresh = 47,
	.gc_dec_pow_measurement_duration = 8192,
	.gc_dig_gain_enable = 0,
	.gc_lmt_overload_high_thresh = 800,
	.gc_lmt_overload_low_thresh = 704,
	.gc_low_power_thresh = 24,
	.gc_max_dig_gain = 15,
	.gc_use_rx_fir_out_for_dec_pwr_meas_enable = 0,
	/* Gain MGC Control */
	.mgc_dec_gain_step = 2,
	.mgc_inc_gain_step = 2,
	.mgc_rx1_ctrl_inp_enable = 0,
	.mgc_rx2_ctrl_inp_enable = 0,
	.mgc_split_table_ctrl_inp_gain_mode = 0,
	/* Gain AGC Control */
	.agc_adc_large_overload_exceed_counter = 10,
	.agc_adc_large_overload_inc_steps = 2,
	.agc_adc_lmt_small_overload_prevent_gain_inc_enable = 0,
	.agc_adc_small_overload_exceed_counter = 10,
	.agc_dig_gain_step_size = 4,
	.agc_dig_saturation_exceed_counter = 3,
	.agc_gain_update_interval_us = 1000,
	.agc_immed_gain_change_if_large_adc_overload_enable = 0,
	.agc_immed_gain_change_if_large_lmt_overload_enable = 0,
	.agc_inner_thresh_high = 10,
	.agc_inner_thresh_high_dec_steps = 1,
	.agc_inner_thresh_low = 12,
	.agc_inner_thresh_low_inc_steps = 1,
	.agc_lmt_overload_large_exceed_counter = 10,
	.agc_lmt_overload_large_inc_steps = 2,
	.agc_lmt_overload_small_exceed_counter = 10,
	.agc_outer_thresh_high = 5,
	.agc_outer_thresh_high_dec_steps = 2,
	.agc_outer_thresh_low = 18,
	.agc_outer_thresh_low_inc_steps = 2,
	.agc_attack_delay_extra_margin_us = 1,
	.agc_sync_for_gain_counter_enable = 0,
	/* Fast AGC */
	.fagc_dec_pow_measuremnt_duration = 64,
	.fagc_state_wait_time_ns = 260,
	/* Fast AGC - Low Power */
	.fagc_allow_agc_gain_increase = 0,
	.fagc_lp_thresh_increment_time = 5,
	.fagc_lp_thresh_increment_steps = 1,
	/* Fast AGC - Lock Level (Lock Level is set via slow AGC inner high threshold) */
	.fagc_lock_level_lmt_gain_increase_en = 1,
	.fagc_lock_level_gain_increase_upper_limit = 5,
	/* Fast AGC - Peak Detectors and Final Settling */
	.fagc_lpf_final_settling_steps = 1,
	.fagc_lmt_final_settling_steps = 1,
	.fagc_final_overrange_count = 3,
	/* Fast AGC - Final Power Test */
	.fagc_gain_increase_after_gain_lock_en = 0,
	/* Fast AGC - Unlocking the Gain */
	.fagc_gain_index_type_after_exit_rx_mode = 0,
	.fagc_use_last_lock_level_for_set_gain_en = 1,
	.fagc_rst_gla_stronger_sig_thresh_exceeded_en = 1,
	.fagc_optimized_gain_offset = 5,
	.fagc_rst_gla_stronger_sig_thresh_above_ll = 10,
	.fagc_rst_gla_engergy_lost_sig_thresh_exceeded_en = 1,
	.fagc_rst_gla_engergy_lost_goto_optim_gain_en = 1,
	.fagc_rst_gla_engergy_lost_sig_thresh_below_ll = 10,
	.fagc_energy_lost_stronger_sig_gain_lock_exit_cnt = 8,
	.fagc_rst_gla_large_adc_overload_en = 1,
	.fagc_rst_gla_large_lmt_overload_en = 1,
	.fagc_rst_gla_en_agc_pulled_high_en = 0,
	.fagc_rst_gla_if_en_agc_pulled_high_mode = 0,
	.fagc_power_measurement_duration_in_state5 = 64,
	.fagc_large_overload_inc_steps = 2,
	/* RSSI Control */
	.rssi_delay = 1,
	.rssi_duration = 1000,
	.rssi_restart_mode = 3,
	.rssi_unit_is_rx_samples_enable = 0,
	.rssi_wait = 1,
	/* Aux ADC Control */
	.aux_adc_decimation = 256,
	.aux_adc_rate = 40000000UL,
	/* AuxDAC Control */
	.aux_dac_manual_mode_enable = 1,
	.aux_dac1_default_value_mV = 0,
	.aux_dac1_active_in_rx_enable = 0,
	.aux_dac1_active_in_tx_enable = 0,
	.aux_dac1_active_in_alert_enable = 0,
	.aux_dac1_rx_delay_us = 0,
	.aux_dac1_tx_delay_us = 0,
	.aux_dac2_default_value_mV = 0,
	.aux_dac2_active_in_rx_enable = 0,
	.aux_dac2_active_in_tx_enable = 0,
	.aux_dac2_active_in_alert_enable = 0,
	.aux_dac2_rx_delay_us = 0,
	.aux_dac2_tx_delay_us = 0,
	/* Temperature Sensor Control */
	.temp_sense_decimation = 256,
	.temp_sense_measurement_interval_ms = 1000,
	.temp_sense_offset_signed = 0xCE,
	.temp_sense_periodic_measurement_enable = 1,
	/* Control Out Setup */
	.ctrl_outs_enable_mask = 0xFF,
	.ctrl_outs_index = 0,
	/* External LNA Control */
	.elna_settling_delay_ns = 0,
	.elna_gain_mdB = 0,
	.elna_bypass_loss_mdB = 0,
	.elna_rx1_gpo0_control_enable = 0,
	.elna_rx2_gpo1_control_enable = 0,
	.elna_gaintable_all_index_enable = 0,
	/* Digital Interface Control */
	.digital_interface_tune_skip_mode = 0,
	.digital_interface_tune_fir_disable = 0,
	.pp_tx_swap_enable = 1,
	.pp_rx_swap_enable = 1,
	.tx_channel_swap_enable = 0,
	.rx_channel_swap_enable = 0,
	.rx_frame_pulse_mode_enable = 1,
	.two_t_two_r_timing_enable = 0,
	.invert_data_bus_enable = 0,
	.invert_data_clk_enable = 0,
	.fdd_alt_word_order_enable = 0,
	.invert_rx_frame_enable = 0,
	.fdd_rx_rate_2tx_enable = 0,
	.swap_ports_enable = 0,
	.single_data_rate_enable = 0,
	.lvds_mode_enable = 1,
	.half_duplex_mode_enable = 0,
	.single_port_mode_enable = 0,
	.full_port_enable = 0,
	.full_duplex_swap_bits_enable = 0,
	.delay_rx_data = 0,
	.rx_data_clock_delay = 0,
	.rx_data_delay = 4,
	.tx_fb_clock_delay = 7,
	.tx_data_delay = 9,
	.lvds_bias_mV = 150,
	.lvds_rx_onchip_termination_enable = 1,
	.rx1rx2_phase_inversion_en = 0,
	.lvds_invert1_control = 0xFF,
	.lvds_invert2_control = 0x0F,
	/* GPO Control */
	.gpo_manual_mode_enable = 0,
	.gpo_manual_mode_enable_mask = 0,
	.gpo0_inactive_state_high_enable = 0,
	.gpo1_inactive_state_high_enable = 0,
	.gpo2_inactive_state_high_enable = 0,
	.gpo3_inactive_state_high_enable = 0,
	.gpo0_slave_rx_enable = 0,
	.gpo0_slave_tx_enable = 0,
	.gpo1_slave_rx_enable = 0,
	.gpo1_slave_tx_enable = 0,
	.gpo2_slave_rx_enable = 0,
	.gpo2_slave_tx_enable = 0,
	.gpo3_slave_rx_enable = 0,
	.gpo3_slave_tx_enable = 0,
	.gpo0_rx_delay_us = 0,
	.gpo0_tx_delay_us = 0,
	.gpo1_rx_delay_us = 0,
	.gpo1_tx_delay_us = 0,
	.gpo2_rx_delay_us = 0,
	.gpo2_tx_delay_us = 0,
	.gpo3_rx_delay_us = 0,
	.gpo3_tx_delay_us = 0,
	/* Tx Monitor Control */
	.low_high_gain_threshold_mdB = 37000,
	.low_gain_dB = 0,
	.high_gain_dB = 24,
	.tx_mon_track_en = 0,
	.one_shot_mode_en = 0,
	.tx_mon_delay = 511,
	.tx_mon_duration = 8192,
	.tx1_mon_front_end_gain = 2,
	.tx2_mon_front_end_gain = 2,
	.tx1_mon_lo_cm = 48,
	.tx2_mon_lo_cm = 48,
	/* GPIO */
	.gpio_resetb  = { .number = LSDR_GPIO_AD_RESETB, .platform_ops = &lsdr_gpio_ops },
	.gpio_sync    = { .number = -1 },
	.gpio_cal_sw1 = { .number = -1 },
	.gpio_cal_sw2 = { .number = -1 },
	/* SPI */
	.spi_param = {
		.device_id    = 0,
		.max_speed_hz = 10000000,
		.chip_select  = 0,
		.mode         = NO_OS_SPI_MODE_1,
		.platform_ops = &lsdr_spi_ops,
	},
	/* LO esterni non usati */
	.ad9361_rfpll_ext_recalc_rate = NULL,
	.ad9361_rfpll_ext_round_rate  = NULL,
	.ad9361_rfpll_ext_set_rate    = NULL,
};

/* ------------------------------------------------------------------------ */

#define CHECK_READY()   do { if (!phy) return -ENODEV; } while (0)

int lsdr_ad9363_init(int mode, int fdd)
{
	int32_t ret;

	if (phy) {
		ad9361_remove(phy);
		phy = NULL;
	}

	init_param.dev_sel = (mode == LSDR_AD_MODE_EXTENDED) ? ID_AD9361 : ID_AD9363A;
	init_param.frequency_division_duplex_mode_enable = fdd ? 1 : 0;
	ret = ad9361_init(&phy, &init_param);
	if (ret < 0) {
		phy = NULL;
		return ret;
	}
	phy_extended = (mode == LSDR_AD_MODE_EXTENDED);

	/* stato iniziale prevedibile: guadagno manuale 30 dB, TX attenuato al massimo */
	ad9361_set_rx_gain_control_mode(phy, 0, RF_GAIN_MGC);
	ad9361_set_rx_rf_gain(phy, 0, 30);
	ad9361_set_tx_attenuation(phy, 0, 89750);
	if (init_param.two_rx_two_tx_mode_enable) {
		ad9361_set_rx_gain_control_mode(phy, 1, RF_GAIN_MGC);
		ad9361_set_rx_rf_gain(phy, 1, 30);
		ad9361_set_tx_attenuation(phy, 1, 89750);
	}
	/* framing LVDS del PL uguale a quello del chip */
	lsdr_adif_set_r1(init_param.two_rx_two_tx_mode_enable ? 0 : 1);
	return 0;
}

int lsdr_ad9363_ready(void)
{
	return phy != NULL;
}

int lsdr_ad9363_is_fdd(void)
{
	return phy != NULL && phy->pdata->fdd;
}

/* il driver ADI accetta in silenzio un LO fuori gamma (arrotonda o ignora l'errore del PLL):
   controllo della gamma prima e rilettura dopo, cosi' il chiamante sa se il LO e' davvero quello */
int32_t ad9361_validate_rfpll(struct ad9361_rf_phy *phy, bool is_tx, uint64_t freq);

static int set_lo(int tx, uint64_t hz)
{
	uint64_t got = 0;
	int32_t ret;

	CHECK_READY();
	ret = ad9361_validate_rfpll(phy, tx ? true : false, hz);
	if (ret < 0)
		return ret;
	ret = tx ? ad9361_set_tx_lo_freq(phy, hz) : ad9361_set_rx_lo_freq(phy, hz);
	if (ret < 0)
		return ret;
	ret = tx ? ad9361_get_tx_lo_freq(phy, &got) : ad9361_get_rx_lo_freq(phy, &got);
	if (ret < 0)
		return ret;
	if (got > hz + 1000U || got + 1000U < hz)
		return -EIO;
	return 0;
}

int lsdr_ad9363_set_rx_lo(uint64_t hz)
{
	return set_lo(0, hz);
}

int lsdr_ad9363_set_tx_lo(uint64_t hz)
{
	return set_lo(1, hz);
}

int lsdr_ad9363_set_rate(uint32_t hz)
{
	CHECK_READY();
	/* in FDD la catena di clock RX/TX è condivisa: imposta entrambe */
	return ad9361_set_rx_sampling_freq(phy, hz);
}

int lsdr_ad9363_set_rx_bw(uint32_t hz)
{
	CHECK_READY();
	return ad9361_set_rx_rf_bandwidth(phy, hz);
}

int lsdr_ad9363_set_tx_bw(uint32_t hz)
{
	CHECK_READY();
	return ad9361_set_tx_rf_bandwidth(phy, hz);
}

int lsdr_ad9363_set_gc_mode(int ch, int gc)
{
	CHECK_READY();
	if (ch < 0 || ch > 1 || gc < LSDR_GC_MANUAL || gc > LSDR_GC_HYBRID_AGC)
		return -EINVAL;
	return ad9361_set_rx_gain_control_mode(phy, (uint8_t)ch, (uint8_t)gc);
}

int lsdr_ad9363_set_rx_gain(int ch, int32_t db)
{
	CHECK_READY();
	if (ch < 0 || ch > 1)
		return -EINVAL;
	return ad9361_set_rx_rf_gain(phy, (uint8_t)ch, db);
}

int lsdr_ad9363_set_tx_atten(int ch, uint32_t mdb)
{
	CHECK_READY();
	if (ch < 0 || ch > 1 || mdb > 89750)
		return -EINVAL;
	return ad9361_set_tx_attenuation(phy, (uint8_t)ch, mdb);
}

int lsdr_ad9363_set_ensm(uint32_t state)
{
	CHECK_READY();
	return ad9361_set_en_state_machine_mode(phy, state);
}

int lsdr_ad9363_bist_prbs(int on)
{
	CHECK_READY();
	return ad9361_bist_prbs(phy, on ? BIST_INJ_RX : BIST_DISABLE);
}

int lsdr_ad9363_bist_loopback(int on)
{
	CHECK_READY();
	return ad9361_bist_loopback(phy, on ? 1 : 0);
}

int lsdr_ad9363_status(lsdr_ad_status_t *st)
{
	struct rf_rssi rssi;
	int ch;

	st->ready = (phy != NULL);
	if (!phy)
		return -ENODEV;

	st->mode = phy_extended ? LSDR_AD_MODE_EXTENDED : LSDR_AD_MODE_AD9363;
	st->fdd  = phy->pdata->fdd ? 1 : 0;
	ad9361_get_en_state_machine_mode(phy, &st->ensm);
	ad9361_get_rx_lo_freq(phy, &st->rx_lo_hz);
	ad9361_get_tx_lo_freq(phy, &st->tx_lo_hz);
	ad9361_get_rx_sampling_freq(phy, &st->rx_fs_hz);
	ad9361_get_tx_sampling_freq(phy, &st->tx_fs_hz);
	ad9361_get_rx_rf_bandwidth(phy, &st->rx_bw_hz);
	ad9361_get_tx_rf_bandwidth(phy, &st->tx_bw_hz);

	st->nch = phy->pdata->rx2tx2 ? 2 : 1;
	for (ch = 0; ch < 2; ch++) {
		st->gc_mode[ch] = 0; st->rx_gain_db[ch] = 0; st->tx_atten_mdb[ch] = 0; st->rssi_mdb[ch] = 0;
		if (ch >= st->nch)
			continue;
		ad9361_get_rx_gain_control_mode(phy, (uint8_t)ch, &st->gc_mode[ch]);
		ad9361_get_rx_rf_gain(phy, (uint8_t)ch, &st->rx_gain_db[ch]);
		ad9361_get_tx_attenuation(phy, (uint8_t)ch, &st->tx_atten_mdb[ch]);
		if (ad9361_get_rx_rssi(phy, (uint8_t)ch, &rssi) == 0 && rssi.multiplier)
			st->rssi_mdb[ch] = -(int32_t)((rssi.symbol * 1000) / (uint32_t)rssi.multiplier);
		else
			st->rssi_mdb[ch] = 0;
	}
	ad9361_get_temperature(phy, &st->temp_mc);
	return 0;
}

int lsdr_ad9363_reg_read(uint16_t reg, uint8_t *val)
{
	int32_t r;

	CHECK_READY();
	r = ad9361_spi_read(phy->spi, reg);
	if (r < 0)
		return r;
	*val = (uint8_t)r;
	return 0;
}

int lsdr_ad9363_reg_write(uint16_t reg, uint8_t val)
{
	CHECK_READY();
	return ad9361_spi_write(phy->spi, reg, val);
}
