/*
 * lsdr_ad9363.h — AD9363 su LibreSDR: inizializzazione e controllo
 */
#ifndef LSDR_AD9363_H
#define LSDR_AD9363_H

#include <stdint.h>

/* Modalità del dispositivo */
#define LSDR_AD_MODE_AD9363     0   /* da datasheet: 325-3800 MHz, BW <= 20 MHz        */
#define LSDR_AD_MODE_EXTENDED   1   /* come AD9361: 70-6000 MHz, BW <= 56 MHz (fuori spec) */

/* Modi di controllo guadagno RX */
#define LSDR_GC_MANUAL          0
#define LSDR_GC_FAST_AGC        1
#define LSDR_GC_SLOW_AGC        2
#define LSDR_GC_HYBRID_AGC      3

/* Stati ENSM */
#define LSDR_ENSM_TX            0
#define LSDR_ENSM_RX            1
#define LSDR_ENSM_ALERT         2
#define LSDR_ENSM_FDD           3
#define LSDR_ENSM_WAIT          4
#define LSDR_ENSM_SLEEP         5

typedef struct {
    int      ready;
    int      mode;              /* LSDR_AD_MODE_*                */
    int      fdd;               /* 1 = FDD (TX+RX), 0 = solo RX (TDD, TX spento) */
    uint32_t ensm;
    uint64_t rx_lo_hz, tx_lo_hz;
    uint32_t rx_fs_hz, tx_fs_hz;
    uint32_t rx_bw_hz, tx_bw_hz;
    uint8_t  gc_mode[2];
    int32_t  rx_gain_db[2];
    uint32_t tx_atten_mdb[2];
    int32_t  rssi_mdb[2];       /* RSSI in milli-dB (negativo = sotto fondo scala) */
    int32_t  temp_mc;           /* temperatura die, milligradi C */
    int      nch;               /* canali attivi: 1 (1R1T, predefinito) o 2 */
} lsdr_ad_status_t;

/* fdd = 0: solo RX (TX spento, il chip scalda meno); fdd = 1: FDD, TX e RX attivi */
int  lsdr_ad9363_init(int mode, int fdd);
int  lsdr_ad9363_is_fdd(void);
int  lsdr_ad9363_ready(void);

int  lsdr_ad9363_set_rx_lo(uint64_t hz);
int  lsdr_ad9363_set_tx_lo(uint64_t hz);
int  lsdr_ad9363_set_rate(uint32_t hz);         /* RX e TX insieme */
int  lsdr_ad9363_set_rx_bw(uint32_t hz);
int  lsdr_ad9363_set_tx_bw(uint32_t hz);
int  lsdr_ad9363_set_gc_mode(int ch, int gc);   /* ch 0/1 */
int  lsdr_ad9363_set_rx_gain(int ch, int32_t db);
int  lsdr_ad9363_set_tx_atten(int ch, uint32_t mdb);
int  lsdr_ad9363_set_ensm(uint32_t state);

/* BIST per il tuning dell'interfaccia dati */
int  lsdr_ad9363_bist_prbs(int on);          /* il chip trasmette PRBS sulla porta RX */
int  lsdr_ad9363_bist_loopback(int on);      /* loopback digitale porta TX -> porta RX */

int  lsdr_ad9363_status(lsdr_ad_status_t *st);

int  lsdr_ad9363_reg_read(uint16_t reg, uint8_t *val);
int  lsdr_ad9363_reg_write(uint16_t reg, uint8_t val);

#endif
