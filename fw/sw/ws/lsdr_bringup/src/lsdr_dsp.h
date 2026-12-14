/*
 * lsdr_dsp.h — catena DSP in PL (PL 0.5: CIC, FIR a fase lineare 127 prese, semibanda /2; NCO e mixer tolti)
 * e memoria di cattura dei punti di prelievo. Registri in lsdr_regs.h (pagina 0x2000).
 */
#ifndef LSDR_DSP_H
#define LSDR_DSP_H

#include <stdint.h>
#include "lsdr_regs.h"

typedef struct {
    int      en;                    /* 1 = catena in funzione dopo APPLY      */
    int      hb;                    /* 1 = semibanda /2 attivo                */
    int      ch;                    /* ignorato dal PL (sempre CH1)           */
    uint32_t r;                     /* decimazione CIC, 1..8192               */
    uint32_t sh, c;                 /* scala CIC (da lsdr_dsp_cic_params)     */
    int32_t  coef[DSP_NTAPS];       /* FIR Q2.16, 65536 = 1.0: h[0..63], h[63] presa centrale */
} lsdr_dsp_cfg_t;

extern const int32_t lsdr_dsp_coef_pass[DSP_NTAPS];   /* passante (presa centrale, ritardo 63 campioni) */
extern const int32_t lsdr_dsp_coef_comp[DSP_NTAPS];   /* compensazione CIC 5 stadi, banda 0..0,2 fs_out */

int      lsdr_dsp_probe(void);                         /* 1 = ID letto */

/* scala del CIC per R e guadagno digitale 2^g (g = 0: guadagno unitario).
 * Formula esatta (interi a 128 bit), uguale ai modelli Python. 0 = ok */
int      lsdr_dsp_cic_params(uint32_t r, int g, uint32_t *sh, uint32_t *c);

void     lsdr_dsp_read_cfg(lsdr_dsp_cfg_t *cfg);           /* registri attuali */
uint32_t lsdr_dsp_status(void);

/* scrive la configurazione e la applica (reset catena, ricarica FIR, riparte se en).
 * Serve DATA_CLK: senza, ritorna XST_DEVICE_BLOCK_NOT_FOUND. */
int      lsdr_dsp_apply(const lsdr_dsp_cfg_t *cfg, uint32_t timeout_ms);

int      lsdr_dsp_router_probe(void);                  /* 1 = blocco DSP v2 con router */

/* cattura n campioni (1..8192) dalla sorgente 'src' del router (DSP_SRC_*); 0 = ok */
int      lsdr_dsp_capture(int src, uint32_t n, uint32_t timeout_ms);
void     lsdr_dsp_cap_read(uint32_t idx, int32_t *i, int32_t *q);

#endif
