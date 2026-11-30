/*
 * lsdr_adif.h — interfaccia dati LVDS AD9363 (PL): stato, sorgenti TX,
 * cattura IQ, tuning dei delay con il PRBS
 */
#ifndef LSDR_ADIF_H
#define LSDR_ADIF_H

#include <stdint.h>

typedef struct {
    uint32_t status;
    uint32_t dclk_khz;
    uint32_t pn1_cnt, pn2_cnt;
    uint32_t ctrl;
} lsdr_adif_status_t;

typedef struct {
    int32_t i1, q1, i2, q2;
} lsdr_iq_t;

int  lsdr_adif_probe(void);                        /* 1 = ID ADIF letto */
void lsdr_adif_status(lsdr_adif_status_t *st);
void lsdr_adif_clear(void);
void lsdr_adif_set_r1(int r1);                     /* 1R1T / 2R2T, deve coincidere con il chip */
void lsdr_adif_set_tx_src(int src);
void lsdr_adif_set_tone(int32_t freq_hz, uint32_t fs_hz, uint32_t amp);

/* cattura n campioni (1..16384); 0 = ok */
int  lsdr_adif_capture(uint32_t n, uint32_t timeout_ms);
void lsdr_adif_cap_read(uint32_t idx, lsdr_iq_t *s);

/* tuning: scansiona 16x16 delay (clock x dati), stampa la mappa e applica il centro.
 * rx: registro 0x006 con BIST PRBS del chip; tx: registro 0x007 con loopback digitale. */
int  lsdr_adif_tune_rx(void);
int  lsdr_adif_tune_tx(void);

#endif
