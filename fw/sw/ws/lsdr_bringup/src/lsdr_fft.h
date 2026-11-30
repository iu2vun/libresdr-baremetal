/*
 * lsdr_fft.h — FFT/IFFT in PL (destinazione 1 del router): configurazione, finestre, lettura dei blocchi.
 * Registri in lsdr_regs.h (pagina 0x4000, memoria d'uscita 0x40000).
 *
 * Livelli: un tono complesso a fondo scala a 24 bit (ampiezza 2^23) all'ingresso dell'FFT, con finestra
 * di guadagno coerente CG, da' |X| = 2^23 * N * CG nel suo bin. Il livello in dBFS di un bin e'
 * 20 log10(|X| * 2^OUT_SHIFT / (2^23 * N * CG)).
 */
#ifndef LSDR_FFT_H
#define LSDR_FFT_H

#include <stdint.h>

typedef enum {
    LSDR_WIN_RECT = 0, LSDR_WIN_HANN, LSDR_WIN_BH4, LSDR_WIN_FLATTOP, LSDR_WIN_KAISER, LSDR_WIN_COUNT
} lsdr_win_t;

typedef enum {
    LSDR_TR_LIVE = 0, LSDR_TR_MAX, LSDR_TR_MIN, LSDR_TR_PAVG, LSDR_TR_LAVG, LSDR_TR_COUNT
} lsdr_tr_mode_t;

typedef struct {
    int      log2n;           /* 6..13 */
    int      inverse;         /* 1 = IFFT (non normalizzata) */
    int      single;          /* 1 = un solo blocco e poi ferma */
    int      shift_view;      /* 1 = lettura centrata sulla continua */
    int      out_shift;       /* 0..15 */
    int      src;             /* sorgente del router (DSP_SRC_*) */
    lsdr_win_t win;
    double   kaiser_beta;
    /* calcolati da lsdr_fft_apply */
    double   cg;              /* guadagno coerente della finestra (somma w / N) */
    double   enbw;            /* banda equivalente di rumore, in bin */
    /* traccia (elaborazione dopo l'FFT) */
    lsdr_tr_mode_t tr_mode;
    uint32_t tr_k;            /* medie: peso 1/min(n, K); 0 vale 1 */
    int      tr_stop;         /* 1 = la traccia si ferma dopo K blocchi */
} lsdr_fft_cfg_t;

extern const char *const lsdr_win_name[LSDR_WIN_COUNT];
extern const char *const lsdr_tr_name[LSDR_TR_COUNT];

int      lsdr_fft_probe(void);
uint32_t lsdr_fft_status(void);
uint32_t lsdr_fft_frames(void);

/* scrive la finestra (a FFT ferma), configura e applica; abilita l'FFT. 0 = ok */
int      lsdr_fft_apply(lsdr_fft_cfg_t *cfg, uint32_t timeout_ms);
int      lsdr_fft_stop(void);

/* attende almeno un blocco nuovo rispetto a 'after' (o il blocco del modo singolo), blocca lo scambio
 * dei buffer (HOLD), legge n bin (I, Q) nell'ordine di lettura e rilascia. In *frame l'indice del
 * blocco d'ingresso letto (campioni frame*N .. frame*N+N-1 dall'APPLY, contando anche i blocchi
 * scartati). 'after' si confronta con il contatore dei blocchi pubblicati (lsdr_fft_frames).
 * I e Q possono essere NULL per leggere solo l'indice. 0 = ok */
int      lsdr_fft_read(const lsdr_fft_cfg_t *cfg, uint32_t after, int32_t *bi, int32_t *bq,
                       uint32_t n, uint32_t *frame, uint32_t timeout_ms);

/* traccia: livelli in 1/256 dB di 10log10(I^2 + Q^2) dei bin d'uscita (I, Q come in lsdr_fft_read) */
int      lsdr_fft_has_trace(void);
uint32_t lsdr_fft_tr_status(void);
uint32_t lsdr_fft_tr_frames(void);
/* applica modo/K/stop di cfg e fa ripartire la traccia (l'FFT continua). 0 = ok */
int      lsdr_fft_tr_apply(const lsdr_fft_cfg_t *cfg, uint32_t timeout_ms);
/* attende una traccia pubblicata nuova rispetto ad 'after' (o la traccia ferma dello stop a K), HOLD,
 * legge n valori nell'ordine di lettura (come lsdr_fft_read) e il blocco FFT in *frame. 0 = ok */
int      lsdr_fft_tr_read(const lsdr_fft_cfg_t *cfg, uint32_t after, uint16_t *t, uint32_t n,
                          uint32_t *frame, uint32_t timeout_ms);
/* livello in dBFS di un valore della traccia */
double   lsdr_fft_tr_dbfs(const lsdr_fft_cfg_t *cfg, uint16_t v);
/* K per una VBW (Hz) data la frequenza dei blocchi fs/N: VBW a -3 dB della media esponenziale ~ fb / (2 pi K) */
uint32_t lsdr_fft_vbw_to_k(double fs_hz, int log2n, double vbw_hz);
double   lsdr_fft_k_to_vbw(double fs_hz, int log2n, uint32_t k);

/* matematica senza libm (il progetto non collega -lm) */
double   lsdr_fm_cos(double x);
double   lsdr_fm_sqrt(double x);
double   lsdr_fm_log10(double x);

/* livello di un bin in dBFS (vedi sopra) */
double   lsdr_fft_dbfs(const lsdr_fft_cfg_t *cfg, int32_t i, int32_t q);

#endif
