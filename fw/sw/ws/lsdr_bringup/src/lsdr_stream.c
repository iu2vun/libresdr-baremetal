/*
 * lsdr_stream.c — vedi lsdr_stream.h
 */
#include "xstatus.h"
#include "sleep.h"
#include "xil_mmu.h"
#include "xil_cache.h"

#include "lsdr_regs.h"
#include "lsdr_stream.h"

static inline u32 str_rd(u32 off)          { return lsdr_rd(LSDR_STR_BASE + off); }
static inline void str_wr(u32 off, u32 v)  { lsdr_wr(LSDR_STR_BASE + off, v); }

static int g_uncached;

int lsdr_stream_probe(void)
{
    return str_rd(STR_REG_ID) == STR_ID_MAGIC;
}

static int wait_clear(u32 mask, uint32_t timeout_ms)
{
    for (;;) {
        if (!(str_rd(STR_REG_STATUS) & mask))
            return XST_SUCCESS;
        if (timeout_ms == 0U)
            return XST_FAILURE;
        timeout_ms--;
        usleep(1000);
    }
}

int lsdr_stream_stop(uint32_t timeout_ms)
{
    u32 t;
    str_wr(STR_REG_CTRL, 0U);
    str_wr(STR_REG_APPLY, 1U);
    if (wait_clear(STR_ST_APPLY, timeout_ms) != XST_SUCCESS)
        return XST_FAILURE;                       /* senza DATA_CLK il dominio fclk non risponde */
    /* svuota i pacchetti gia' pronti: tutto cio' che e' scritto si considera letto */
    for (t = 0; t < timeout_ms; t++) {
        str_wr(STR_REG_RP, str_rd(STR_REG_WP));
        if (!(str_rd(STR_REG_STATUS) & STR_ST_BUSY))
            return XST_SUCCESS;
        usleep(1000);
    }
    return XST_FAILURE;
}

int lsdr_stream_start(const lsdr_stream_cfg_t *cfg, uint32_t timeout_ms)
{
    u32 ctrl, a;
    if (cfg->src < 0 || cfg->src >= DSP_SRC_COUNT || cfg->fmt > LSDR_IQ_12 || cfg->shift < 0 || cfg->shift > 23 ||
        cfg->log2w < 6 || cfg->log2w > 10)
        return XST_INVALID_PARAM;
    if (!(lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;
    if (!g_uncached) {
        /* il buffer e' scritto dal PL e letto dall'USB: niente cache (sezioni da 1 MB) */
        Xil_DCacheFlush();
        for (a = 0; a < (1U << LSDR_STR_RING_LOG2); a += 0x100000U)
            Xil_SetTlbAttributes(LSDR_STR_RING_ADDR + a, NORM_NONCACHE);
        g_uncached = 1;
    }
    if (lsdr_stream_stop(timeout_ms) != XST_SUCCESS)
        return XST_FAILURE;
    str_wr(STR_REG_RING_BASE, LSDR_STR_RING_ADDR);
    str_wr(STR_REG_RING_LOG2, LSDR_STR_RING_LOG2);
    str_wr(STR_REG_TR_DECIM, cfg->tr_decim ? cfg->tr_decim : 1U);
    lsdr_wr(LSDR_RTR_BASE + RTR_REG_DST_SEL0 + 4U * RTR_DST_STREAM, (u32)cfg->src);
    ctrl = (cfg->iq_on ? 1U : 0U) | ((u32)cfg->fmt << 2) | ((u32)cfg->shift << 4) |
           ((u32)cfg->log2w << 12);
    str_wr(STR_REG_CTRL, ctrl);
    str_wr(STR_REG_RP, 0U);
    str_wr(STR_REG_APPLY, 3U);                    /* applica e azzera il buffer */
    if (wait_clear(STR_ST_APPLY | STR_ST_RST, timeout_ms) != XST_SUCCESS)
        return XST_FAILURE;
    str_wr(STR_REG_RP, 0U);
    return XST_SUCCESS;
}

void lsdr_stream_stat(lsdr_stream_stat_t *st)
{
    st->wp = str_rd(STR_REG_WP);
    st->rp = str_rd(STR_REG_RP);
    st->status = str_rd(STR_REG_STATUS);
    st->pkts = str_rd(STR_REG_PKTS);
    st->iq_drop = str_rd(STR_REG_IQ_DROP);
    st->tr_drop = str_rd(STR_REG_TR_DROP);
    st->iq_pkts = str_rd(STR_REG_IQ_PKTS);
    st->tr_pkts = str_rd(STR_REG_TR_PKTS);
}

uint32_t lsdr_stream_wp(void)          { return str_rd(STR_REG_WP); }
void     lsdr_stream_set_rp(uint32_t rp) { str_wr(STR_REG_RP, rp); }
uint32_t lsdr_stream_ring_size(void)   { return 1U << LSDR_STR_RING_LOG2; }

volatile const uint64_t *lsdr_stream_ptr(uint32_t pos)
{
    return (volatile const uint64_t *)(uintptr_t)(LSDR_STR_RING_ADDR + (pos & ((1U << LSDR_STR_RING_LOG2) - 1U)));
}

uint32_t lsdr_stream_spp(const lsdr_stream_cfg_t *cfg)
{
    if (cfg->fmt == LSDR_IQ_12)
        return 2U << cfg->log2w;                 /* 3/4 delle parole, 8 campioni ogni 3 parole */
    return (1U << cfg->log2w) * (cfg->fmt == LSDR_IQ_8 ? 4U : cfg->fmt == LSDR_IQ_16 ? 2U : 1U);
}

uint32_t lsdr_stream_payload(const lsdr_stream_cfg_t *cfg)
{
    return (cfg->fmt == LSDR_IQ_12) ? (24U << cfg->log2w) / 4U : 8U << cfg->log2w;
}
