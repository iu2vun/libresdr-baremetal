/*
 * lsdr_stream.h — streaming del PL verso un buffer circolare in DDR (registri in lsdr_regs.h, pagina 0x5000).
 * Il PL scrive pacchetti {intestazione 32 byte + dati}; chi consuma legge WP, usa i byte fino a WP e scrive RP.
 */
#ifndef LSDR_STREAM_H
#define LSDR_STREAM_H

#include <stdint.h>

#define LSDR_STR_RING_ADDR   0x3E000000U    /* ultimi 32 MB della DDR da 1 GB */
#define LSDR_STR_RING_LOG2   25U

/* LSDR_IQ_12: 12+12 bit impacchettati, 3 byte per campione (STR VERSION 3, PL 0.5) */
typedef enum { LSDR_IQ_8 = 0, LSDR_IQ_16 = 1, LSDR_IQ_32 = 2, LSDR_IQ_12 = 3 } lsdr_iq_fmt_t;

typedef struct {
    int      iq_on;
    int      src;           /* sorgente del router (DSP_SRC_*) */
    lsdr_iq_fmt_t fmt;
    int      shift;         /* 0..23, per 8/12/16 bit */
    int      log2w;         /* 6..10: parole da 64 bit per pacchetto I/Q */
    int      tr_on;         /* ignorato da STR VERSION 3 (niente tracce nel PL) */
    uint32_t tr_decim;
} lsdr_stream_cfg_t;

typedef struct {
    uint32_t wp, rp, status, pkts, iq_drop, tr_drop, iq_pkts, tr_pkts;
} lsdr_stream_stat_t;

int      lsdr_stream_probe(void);
/* buffer non in cache, ferma lo streaming, applica cfg, azzera il buffer e riparte. 0 = ok */
int      lsdr_stream_start(const lsdr_stream_cfg_t *cfg, uint32_t timeout_ms);
int      lsdr_stream_stop(uint32_t timeout_ms);
void     lsdr_stream_stat(lsdr_stream_stat_t *st);
uint32_t lsdr_stream_wp(void);
void     lsdr_stream_set_rp(uint32_t rp);
uint32_t lsdr_stream_ring_size(void);
/* puntatore ai dati del buffer per un contatore di byte (WP/RP sono contatori totali mod 2^32) */
volatile const uint64_t *lsdr_stream_ptr(uint32_t pos);
/* campioni per pacchetto I/Q; byte di dati per pacchetto */
uint32_t lsdr_stream_spp(const lsdr_stream_cfg_t *cfg);
uint32_t lsdr_stream_payload(const lsdr_stream_cfg_t *cfg);

#endif
