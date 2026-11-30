/*
 * lsdr_dsp.c — vedi lsdr_dsp.h
 */
#include "xstatus.h"
#include "sleep.h"

#include "lsdr_regs.h"
#include "lsdr_dsp.h"

static inline u32 dsp_rd(u32 off)          { return lsdr_rd(LSDR_DSP_BASE + off); }
static inline void dsp_wr(u32 off, u32 v)  { lsdr_wr(LSDR_DSP_BASE + off, v); }

const int32_t lsdr_dsp_coef_pass[15] = { 65536, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 };

/* tools: design_comp(15, 0.2) in hw/sim/check_dsp_fir.py (minimi quadrati, |sinc|^5) */
const int32_t lsdr_dsp_coef_comp[15] = {
    445, -1298, 764, 1578, -986, -4352, -5989, 85223, -5989, -4352, -986, 1578, 764, -1298, 445
};

int lsdr_dsp_probe(void)
{
    return dsp_rd(DSP_REG_ID) == DSP_ID_MAGIC;
}

int lsdr_dsp_router_probe(void)
{
    return dsp_rd(DSP_REG_VERSION) >= 2U && lsdr_rd(LSDR_RTR_BASE + RTR_REG_ID) == RTR_ID_MAGIC;
}

/* ---------------- interi a 128 bit (4 parole, w[0] meno significativa) ---------------- */
typedef struct { u32 w[4]; } u128_t;

static void u128_set(u128_t *a, u32 v)        { a->w[0] = v; a->w[1] = a->w[2] = a->w[3] = 0U; }

static void u128_mul32(u128_t *a, u32 m)
{
    u64 carry = 0;
    int i;
    for (i = 0; i < 4; i++) {
        u64 t = (u64)a->w[i] * m + carry;
        a->w[i] = (u32)t;
        carry = t >> 32;
    }
}

static void u128_add(u128_t *a, const u128_t *b)
{
    u64 carry = 0;
    int i;
    for (i = 0; i < 4; i++) {
        u64 t = (u64)a->w[i] + b->w[i] + carry;
        a->w[i] = (u32)t;
        carry = t >> 32;
    }
}

static void u128_sub(u128_t *a, const u128_t *b)      /* a >= b */
{
    u64 borrow = 0;
    int i;
    for (i = 0; i < 4; i++) {
        u64 t = (u64)a->w[i] - b->w[i] - borrow;
        a->w[i] = (u32)t;
        borrow = (t >> 63) & 1U;
    }
}

static int u128_cmp(const u128_t *a, const u128_t *b)
{
    int i;
    for (i = 3; i >= 0; i--) {
        if (a->w[i] != b->w[i]) return (a->w[i] > b->w[i]) ? 1 : -1;
    }
    return 0;
}

static void u128_shr1(u128_t *a)
{
    int i;
    for (i = 0; i < 3; i++) a->w[i] = (a->w[i] >> 1) | (a->w[i + 1] << 31);
    a->w[3] >>= 1;
}

static void u128_shl1(u128_t *a)
{
    int i;
    for (i = 3; i > 0; i--) a->w[i] = (a->w[i] << 1) | (a->w[i - 1] >> 31);
    a->w[0] <<= 1;
}

static int u128_bitlen(const u128_t *a)
{
    int i, b;
    for (i = 3; i >= 0; i--) {
        if (a->w[i]) {
            for (b = 31; b >= 0; b--) if (a->w[i] & (1U << b)) return i * 32 + b + 1;
        }
    }
    return 0;
}

static int u128_bit(const u128_t *a, int n) { return (int)((a->w[n >> 5] >> (n & 31)) & 1U); }

int lsdr_dsp_cic_params(uint32_t r, int g, uint32_t *sh, uint32_t *c)
{
    u128_t gt, t, num, rem, half;
    u64 q = 0;
    int ceil_l, k, i, s;

    if (r < 1U || r > DSP_R_MAX)
        return XST_INVALID_PARAM;

    /* Gt = R^5 */
    u128_set(&gt, 1U);
    for (i = 0; i < 5; i++) u128_mul32(&gt, r);

    /* ceil_l = bit_length(Gt - 1) */
    t = gt;
    { u128_t one; u128_set(&one, 1U); u128_sub(&t, &one); }
    ceil_l = u128_bitlen(&t);

    s = ceil_l - g;
    if (s < 0 || s > 127)
        return XST_INVALID_PARAM;

    /* C = (2^(ceil_l+17) + Gt/2) / Gt, limitato a 2^18-1 */
    u128_set(&num, 0U);
    k = ceil_l + 17;
    num.w[k >> 5] = 1U << (k & 31);
    half = gt;
    u128_shr1(&half);
    u128_add(&num, &half);

    u128_set(&rem, 0U);
    for (i = u128_bitlen(&num) - 1; i >= 0; i--) {
        u128_shl1(&rem);
        rem.w[0] |= (u32)u128_bit(&num, i);
        q <<= 1;
        if (u128_cmp(&rem, &gt) >= 0) {
            u128_sub(&rem, &gt);
            q |= 1U;
        }
    }
    if (q > 0x3FFFFU) q = 0x3FFFFU;

    *sh = (uint32_t)s;
    *c  = (uint32_t)q;
    return XST_SUCCESS;
}

uint32_t lsdr_dsp_nco_inc(int64_t f_mhz, uint32_t fs_hz)
{
    u64 a = (f_mhz < 0) ? (u64)(-f_mhz) : (u64)f_mhz;
    u64 hi = (a / 1000U) << 32;                 /* a < 2^36 mHz: nessun overflow a 64 bit */
    u64 lo = ((a % 1000U) << 32) / 1000U;
    u32 inc = (fs_hz != 0U) ? (u32)((hi + lo + fs_hz / 2U) / fs_hz) : 0U;
    return (f_mhz < 0) ? (u32)(0U - inc) : inc;
}

int32_t lsdr_dsp_nco_hz(uint32_t inc, uint32_t fs_hz)
{
    int64_t v = (int64_t)(int32_t)inc * (int64_t)fs_hz;
    return (int32_t)((v + (v >= 0 ? (1LL << 31) : -(1LL << 31))) / (1LL << 32));
}

void lsdr_dsp_read_cfg(lsdr_dsp_cfg_t *cfg)
{
    u32 ctrl = dsp_rd(DSP_REG_CTRL);
    int k;

    cfg->en       = (ctrl & DSP_CTRL_EN) ? 1 : 0;
    cfg->hb       = (ctrl & DSP_CTRL_HB) ? 1 : 0;
    cfg->ch       = (ctrl & DSP_CTRL_CH2) ? 1 : 0;
    cfg->nco_inc  = dsp_rd(DSP_REG_NCO_INC);
    cfg->nco_poff = dsp_rd(DSP_REG_NCO_POFF);
    cfg->r        = (dsp_rd(DSP_REG_CIC_RM1) & 0x1FFFU) + 1U;
    cfg->sh       = dsp_rd(DSP_REG_CIC_SH) & 0x7FU;
    cfg->c        = dsp_rd(DSP_REG_CIC_C) & 0x3FFFFU;
    for (k = 0; k < DSP_NTAPS; k++)
        cfg->coef[k] = (int32_t)dsp_rd(DSP_REG_COEF0 + 4U * (u32)k);
}

uint32_t lsdr_dsp_status(void)
{
    return dsp_rd(DSP_REG_STATUS);
}

int lsdr_dsp_apply(const lsdr_dsp_cfg_t *cfg, uint32_t timeout_ms)
{
    int k;

    if (cfg->r < 1U || cfg->r > DSP_R_MAX || cfg->sh > 127U || cfg->c > 0x3FFFFU)
        return XST_INVALID_PARAM;
    for (k = 0; k < DSP_NTAPS; k++)
        if (cfg->coef[k] < -131072 || cfg->coef[k] > 131071)
            return XST_INVALID_PARAM;
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;              /* nessun DATA_CLK: l_clk fermo */

    dsp_wr(DSP_REG_CTRL, (cfg->en ? DSP_CTRL_EN : 0U) | (cfg->hb ? DSP_CTRL_HB : 0U) |
                         (cfg->ch ? DSP_CTRL_CH2 : 0U));
    dsp_wr(DSP_REG_NCO_INC,  cfg->nco_inc);
    dsp_wr(DSP_REG_NCO_POFF, cfg->nco_poff);
    dsp_wr(DSP_REG_CIC_RM1,  cfg->r - 1U);
    dsp_wr(DSP_REG_CIC_SH,   cfg->sh);
    dsp_wr(DSP_REG_CIC_C,    cfg->c);
    for (k = 0; k < DSP_NTAPS; k++)
        dsp_wr(DSP_REG_COEF0 + 4U * (u32)k, (u32)cfg->coef[k] & 0x3FFFFU);
    usleep(10);                                     /* registri quasi statici verso l_clk */
    dsp_wr(DSP_REG_APPLY, 1U);
    for (;;) {
        usleep(100);
        if (!(dsp_rd(DSP_REG_STATUS) & DSP_ST_APPLY_BUSY))
            return XST_SUCCESS;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(900);
    }
}

int lsdr_dsp_capture(int src, uint32_t n, uint32_t timeout_ms)
{
    if (n == 0U || n > DSP_CAP_MAX || src < 0 || src >= DSP_SRC_COUNT)
        return XST_INVALID_PARAM;
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;
    if (dsp_rd(DSP_REG_CAP_STAT) & 1U)
        return XST_DEVICE_BUSY;                     /* cattura precedente non finita */

    lsdr_wr(LSDR_RTR_BASE + RTR_REG_DST_SEL0 + 4U * RTR_DST_CAPTURE, (u32)src);
    dsp_wr(DSP_REG_CAP_LEN, n);
    usleep(10);
    dsp_wr(DSP_REG_CAP_CTRL, 1U);
    for (;;) {
        usleep(100);
        if (!(dsp_rd(DSP_REG_CAP_STAT) & 1U))
            return XST_SUCCESS;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(900);
    }
}

void lsdr_dsp_cap_read(uint32_t idx, int32_t *i, int32_t *q)
{
    *i = (int32_t)lsdr_rd(LSDR_DSP_CAP_BASE + 8U * idx);
    *q = (int32_t)lsdr_rd(LSDR_DSP_CAP_BASE + 8U * idx + 4U);
}
