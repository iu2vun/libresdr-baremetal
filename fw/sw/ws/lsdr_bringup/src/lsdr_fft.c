/*
 * lsdr_fft.c — vedi lsdr_fft.h
 */
#include "xstatus.h"
#include "sleep.h"

#include "lsdr_regs.h"
#include "lsdr_fft.h"

const char *const lsdr_win_name[LSDR_WIN_COUNT] = {
    "rettangolare", "Hann", "Blackman-Harris 4", "flat-top", "Kaiser"
};

const char *const lsdr_tr_name[LSDR_TR_COUNT] = {
    "live", "max hold", "min hold", "media di potenza", "media logaritmica"
};

static inline u32 fft_rd(u32 off)          { return lsdr_rd(LSDR_FFT_BASE + off); }
static inline void fft_wr(u32 off, u32 v)  { lsdr_wr(LSDR_FFT_BASE + off, v); }

/* ---------------- matematica minima (doppia precisione) ---------------- */
#define FM_PI 3.14159265358979323846

double lsdr_fm_cos(double x)
{
    double x2, t, s;
    int k;
    /* riduzione a [-pi, pi] */
    if (x > FM_PI || x < -FM_PI) {
        double n = x / (2.0 * FM_PI);
        long long ni = (long long)(n >= 0 ? n + 0.5 : n - 0.5);
        x -= (double)ni * 2.0 * FM_PI;
    }
    /* cos(x) = -cos(x - pi) per |x| > pi/2: serie piu' corta */
    s = 1.0;
    if (x > FM_PI / 2) { x -= FM_PI; s = -1.0; }
    else if (x < -FM_PI / 2) { x += FM_PI; s = -1.0; }
    x2 = x * x;
    t = 1.0;
    {
        double sum = 1.0;
        for (k = 1; k < 14; k++) {
            t *= -x2 / (double)((2 * k - 1) * (2 * k));
            sum += t;
        }
        return s * sum;
    }
}

double lsdr_fm_sqrt(double x)
{
    double r;
    int k;
    if (x <= 0.0) return 0.0;
    r = x > 1.0 ? x : 1.0;
    for (k = 0; k < 200; k++) {
        double n = 0.5 * (r + x / r);
        if (n == r) break;
        r = n;
    }
    return r;
}

double lsdr_fm_log10(double x)
{
    /* x = m * 2^e con m in [1, 2): log2(m) con la serie di atanh, poi conversione */
    union { double d; u64 u; } v;
    int e;
    double m, z, z2, t, s;
    int k;
    if (x <= 0.0) return -400.0;
    v.d = x;
    e = (int)((v.u >> 52) & 0x7FF) - 1023;
    v.u = (v.u & 0x000FFFFFFFFFFFFFULL) | 0x3FF0000000000000ULL;
    m = v.d;
    if (e == -1023) return -400.0;                 /* denormali: trascurabili */
    z = (m - 1.0) / (m + 1.0);
    z2 = z * z;
    t = z;
    s = 0.0;
    for (k = 1; k < 60; k += 2) {
        s += t / (double)k;
        t *= z2;
    }
    /* ln(m) = 2 s; log10(x) = (ln m + e ln 2) / ln 10 */
    return (2.0 * s + (double)e * 0.69314718055994530942) * 0.43429448190325182765;
}

static double fm_i0(double z)
{
    double s = 1.0, t = 1.0;
    int k;
    for (k = 1; k < 500; k++) {
        t *= (z / (2.0 * k)) * (z / (2.0 * k));
        s += t;
        if (t < 1e-17 * s) break;
    }
    return s;
}

/* stesse formule di tools/fft_model.make_window */
static double win_value(lsdr_win_t w, uint32_t k, uint32_t n, double beta)
{
    double x = 2.0 * FM_PI * (double)k / (double)n;
    switch (w) {
    case LSDR_WIN_HANN:
        return 0.5 - 0.5 * lsdr_fm_cos(x);
    case LSDR_WIN_BH4:
        return 0.35875 - 0.48829 * lsdr_fm_cos(x) + 0.14128 * lsdr_fm_cos(2 * x) - 0.01168 * lsdr_fm_cos(3 * x);
    case LSDR_WIN_FLATTOP:
        return 0.21557895 - 0.41663158 * lsdr_fm_cos(x) + 0.277263158 * lsdr_fm_cos(2 * x)
               - 0.083578947 * lsdr_fm_cos(3 * x) + 0.006947368 * lsdr_fm_cos(4 * x);
    case LSDR_WIN_KAISER: {
        double r = 2.0 * (double)k / (double)n - 1.0;
        double a = 1.0 - r * r;
        return fm_i0(beta * lsdr_fm_sqrt(a > 0 ? a : 0)) / fm_i0(beta);
    }
    default:
        return 1.0;
    }
}

int lsdr_fft_probe(void)
{
    return fft_rd(FFT_REG_ID) == FFT_ID_MAGIC;
}

uint32_t lsdr_fft_status(void) { return fft_rd(FFT_REG_STATUS); }
uint32_t lsdr_fft_frames(void) { return fft_rd(FFT_REG_FRAMES); }

static int wait_apply(uint32_t timeout_ms)
{
    for (;;) {
        usleep(100);
        if (!(fft_rd(FFT_REG_STATUS) & FFT_ST_APPLY_BUSY))
            return XST_SUCCESS;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(900);
    }
}

int lsdr_fft_stop(void)
{
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;
    fft_wr(FFT_REG_CTRL, 0U);
    usleep(10);
    fft_wr(FFT_REG_APPLY, 1U);
    return wait_apply(100U);
}

int lsdr_fft_apply(lsdr_fft_cfg_t *cfg, uint32_t timeout_ms)
{
    uint32_t n, k;
    double sw = 0.0, sw2 = 0.0;
    u32 ctrl;
    int ret;

    if (cfg->tr_mode < 0 || cfg->tr_mode >= LSDR_TR_COUNT || cfg->tr_k > 65535U)
        return XST_INVALID_PARAM;
    if (cfg->log2n < FFT_L_MIN || cfg->log2n > FFT_L_MAX || cfg->out_shift < 0 || cfg->out_shift > 15 ||
        cfg->src < 0 || cfg->src >= DSP_SRC_COUNT || cfg->win < 0 || cfg->win >= LSDR_WIN_COUNT)
        return XST_INVALID_PARAM;
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;              /* senza DATA_CLK l'APPLY non termina */
    n = 1U << cfg->log2n;

    /* ferma l'FFT prima di riscrivere la finestra (la RAM e' letta nel dominio l_clk) */
    ret = lsdr_fft_stop();
    if (ret != XST_SUCCESS)
        return ret;

    if (cfg->win != LSDR_WIN_RECT) {
        fft_wr(FFT_REG_WIN_ADDR, 0U);
        for (k = 0; k < n; k++) {
            double w = win_value(cfg->win, k, n, cfg->kaiser_beta);
            long q = (long)(w * (double)FFT_WIN_ONE + 0.5);
            if (q < 0) q = 0;
            if (q > (long)FFT_WIN_ONE - 1) q = (long)FFT_WIN_ONE - 1;
            fft_wr(FFT_REG_WIN_DATA, (u32)q);
            w = (double)q / (double)FFT_WIN_ONE;          /* valori effettivi per CG e ENBW */
            sw += w;
            sw2 += w * w;
        }
        cfg->cg = sw / (double)n;
        cfg->enbw = (double)n * sw2 / (sw * sw);
    } else {
        cfg->cg = 1.0;
        cfg->enbw = 1.0;
    }

    /* traccia: applicata insieme all'APPLY dell'FFT (che la fa ripartire) */
    fft_wr(FFT_REG_TR_CTRL, ((u32)cfg->tr_mode & 7U) | (cfg->tr_stop ? 0x10U : 0U));
    fft_wr(FFT_REG_TR_COUNT, cfg->tr_k & 0xFFFFU);

    /* sorgente del router per la destinazione FFT, applicata insieme all'APPLY dell'FFT */
    lsdr_wr(LSDR_RTR_BASE + RTR_REG_DST_SEL0 + 4U * RTR_DST_FFT, (u32)cfg->src);
    fft_wr(FFT_REG_LOG2N, (u32)cfg->log2n);
    fft_wr(FFT_REG_OUT_SHIFT, (u32)cfg->out_shift);
    ctrl = FFT_CTRL_EN;
    if (cfg->inverse)            ctrl |= FFT_CTRL_INV;
    if (cfg->win != LSDR_WIN_RECT) ctrl |= FFT_CTRL_WIN;
    if (cfg->single)             ctrl |= FFT_CTRL_SINGLE;
    if (cfg->shift_view)         ctrl |= FFT_CTRL_SHIFT;
    fft_wr(FFT_REG_CTRL, ctrl);
    usleep(10);
    fft_wr(FFT_REG_APPLY, 1U);
    return wait_apply(timeout_ms);
}

int lsdr_fft_read(const lsdr_fft_cfg_t *cfg, uint32_t after, int32_t *bi, int32_t *bq,
                  uint32_t n, uint32_t *frame, uint32_t timeout_ms)
{
    u32 ctrl = fft_rd(FFT_REG_CTRL);
    u32 k, f;
    int ret = XST_SUCCESS;

    if (n > (1U << cfg->log2n))
        return XST_INVALID_PARAM;
    /* attesa di un blocco nuovo (o del blocco del modo singolo) */
    for (;;) {
        u32 st = fft_rd(FFT_REG_STATUS);
        f = fft_rd(FFT_REG_FRAMES);
        if (cfg->single ? (st & FFT_ST_DONE) != 0 : f > after)
            break;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(1000);
    }
    /* HOLD: nessuno scambio di buffer durante la lettura */
    fft_wr(FFT_REG_CTRL, ctrl | FFT_CTRL_HOLD);
    for (k = 0; k < 1000U; k++) {
        if (fft_rd(FFT_REG_STATUS) & FFT_ST_HOLD) break;
        usleep(1);
    }
    if (k == 1000U) ret = XST_FAILURE;
    usleep(2);                                       /* ultimo scambio prima del HOLD gia' visibile */
    if (frame) *frame = fft_rd(FFT_REG_FRAME_SEQ);
    if (bi && bq) {
        for (k = 0; k < n; k++) {
            bi[k] = (int32_t)lsdr_rd(LSDR_FFT_MEM + 8U * k);
            bq[k] = (int32_t)lsdr_rd(LSDR_FFT_MEM + 8U * k + 4U);
        }
    }
    fft_wr(FFT_REG_CTRL, ctrl & ~FFT_CTRL_HOLD);
    return ret;
}

double lsdr_fft_dbfs(const lsdr_fft_cfg_t *cfg, int32_t i, int32_t q)
{
    double p = (double)i * (double)i + (double)q * (double)q;
    double ref = 8388608.0 * (double)(1U << cfg->log2n) * cfg->cg / (double)(1U << cfg->out_shift);
    if (p <= 0.0) return -300.0;
    return 10.0 * lsdr_fm_log10(p / (ref * ref));
}

/* ---------------- traccia ---------------- */
int lsdr_fft_has_trace(void)
{
    return lsdr_fft_probe() && (fft_rd(FFT_REG_CAPS) & FFT_CAPS_TRACE) != 0;
}

uint32_t lsdr_fft_tr_status(void) { return fft_rd(FFT_REG_TR_STATUS); }
uint32_t lsdr_fft_tr_frames(void) { return fft_rd(FFT_REG_TR_FRAMES); }

int lsdr_fft_tr_apply(const lsdr_fft_cfg_t *cfg, uint32_t timeout_ms)
{
    if (cfg->tr_mode < 0 || cfg->tr_mode >= LSDR_TR_COUNT || cfg->tr_k > 65535U)
        return XST_INVALID_PARAM;
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;
    fft_wr(FFT_REG_TR_CTRL, ((u32)cfg->tr_mode & 7U) | (cfg->tr_stop ? 0x10U : 0U));
    fft_wr(FFT_REG_TR_COUNT, cfg->tr_k & 0xFFFFU);
    fft_wr(FFT_REG_TR_APPLY, 1U);
    for (;;) {
        usleep(10);
        if (!(fft_rd(FFT_REG_TR_STATUS) & FFT_TR_ST_BUSY))
            return XST_SUCCESS;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(990);
    }
}

int lsdr_fft_tr_read(const lsdr_fft_cfg_t *cfg, uint32_t after, uint16_t *t, uint32_t n,
                     uint32_t *frame, uint32_t timeout_ms)
{
    u32 ctrl = fft_rd(FFT_REG_CTRL);
    u32 k, f, w;
    int ret = XST_SUCCESS;

    if (n > (1U << cfg->log2n) || (n & 1U))
        return XST_INVALID_PARAM;
    for (;;) {
        f = fft_rd(FFT_REG_TR_FRAMES);
        if (f > after || (f > 0U && (fft_rd(FFT_REG_TR_STATUS) & FFT_TR_ST_DONE)))
            break;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(1000);
    }
    fft_wr(FFT_REG_CTRL, ctrl | FFT_CTRL_HOLD);
    for (k = 0; k < 1000U; k++) {
        if (fft_rd(FFT_REG_STATUS) & FFT_ST_HOLD) break;
        usleep(1);
    }
    if (k == 1000U) ret = XST_FAILURE;
    usleep(2);
    if (frame) *frame = fft_rd(FFT_REG_TR_SEQ);
    if (t) {
        for (k = 0; k < n / 2U; k++) {
            w = lsdr_rd(LSDR_FFT_TRACE + 4U * k);
            t[2U * k]      = (uint16_t)(w & 0xFFFFU);
            t[2U * k + 1U] = (uint16_t)(w >> 16);
        }
    }
    fft_wr(FFT_REG_CTRL, ctrl & ~FFT_CTRL_HOLD);
    return ret;
}

double lsdr_fft_tr_dbfs(const lsdr_fft_cfg_t *cfg, uint16_t v)
{
    double ref = 8388608.0 * (double)(1U << cfg->log2n) * cfg->cg / (double)(1U << cfg->out_shift);
    return (double)v / 256.0 - 20.0 * lsdr_fm_log10(ref);
}

uint32_t lsdr_fft_vbw_to_k(double fs_hz, int log2n, double vbw_hz)
{
    double fb = fs_hz / (double)(1U << log2n), k;
    if (vbw_hz <= 0.0 || fb <= 0.0) return 1U;
    k = fb / (2.0 * FM_PI * vbw_hz) + 0.5;
    if (k < 1.0) return 1U;
    if (k > 65535.0) return 65535U;
    return (uint32_t)k;
}

double lsdr_fft_k_to_vbw(double fs_hz, int log2n, uint32_t k)
{
    double fb = fs_hz / (double)(1U << log2n);
    return fb / (2.0 * FM_PI * (double)(k ? k : 1U));
}
