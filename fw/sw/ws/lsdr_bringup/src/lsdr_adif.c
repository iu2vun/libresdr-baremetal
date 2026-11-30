/*
 * lsdr_adif.c — vedi lsdr_adif.h
 */
#include <stdio.h>
#include "xil_printf.h"
#include "xstatus.h"
#include "sleep.h"

#include "lsdr_regs.h"
#include "lsdr_adif.h"
#include "lsdr_ad9363.h"

#define AD_REG_RX_CLK_DATA_DELAY    0x006
#define AD_REG_TX_CLK_DATA_DELAY    0x007

static inline u32 adif_rd(u32 off)         { return lsdr_rd(LSDR_ADIF_BASE + off); }
static inline void adif_wr(u32 off, u32 v) { lsdr_wr(LSDR_ADIF_BASE + off, v); }

int lsdr_adif_probe(void)
{
    return adif_rd(ADIF_REG_ID) == ADIF_ID_MAGIC;
}

void lsdr_adif_status(lsdr_adif_status_t *st)
{
    st->status   = adif_rd(ADIF_REG_STATUS);
    st->dclk_khz = adif_rd(ADIF_REG_DCLK_KHZ);
    st->pn1_cnt  = adif_rd(ADIF_REG_PN1_CNT);
    st->pn2_cnt  = adif_rd(ADIF_REG_PN2_CNT);
    st->ctrl     = adif_rd(ADIF_REG_CTRL);
}

void lsdr_adif_clear(void)
{
    adif_wr(ADIF_REG_CLEAR, 1U);
}

void lsdr_adif_set_r1(int r1)
{
    u32 c = adif_rd(ADIF_REG_CTRL);
    c = r1 ? (c | 1U) : (c & ~1U);
    adif_wr(ADIF_REG_CTRL, c);
}

void lsdr_adif_set_tx_src(int src)
{
    u32 c = adif_rd(ADIF_REG_CTRL) & ~(7U << 4);
    adif_wr(ADIF_REG_CTRL, c | (((u32)src & 7U) << 4));
}

void lsdr_adif_set_tone(int32_t freq_hz, uint32_t fs_hz, uint32_t amp)
{
    u64 a = (freq_hz < 0) ? (u64)(-(int64_t)freq_hz) : (u64)freq_hz;
    u32 inc = (fs_hz != 0) ? (u32)((a << 32) / fs_hz) : 0U;
    if (freq_hz < 0)
        inc = (u32)(0U - inc);
    if (amp > 2047U) amp = 2047U;
    adif_wr(ADIF_REG_TONE_INC, inc);
    adif_wr(ADIF_REG_TONE_AMP, amp);
}

int lsdr_adif_capture(uint32_t n, uint32_t timeout_ms)
{
    if (n == 0 || n > ADIF_CAP_MAX)
        return XST_INVALID_PARAM;
    if (!(adif_rd(ADIF_REG_STATUS) & ADIF_ST_DCLK))
        return XST_DEVICE_BLOCK_NOT_FOUND;      /* nessun DATA_CLK */

    adif_wr(ADIF_REG_CAP_LEN, n);
    usleep(100);                                /* la config attraversa il dominio l_clk */
    adif_wr(ADIF_REG_CAP_CTRL, 1U);
    while (timeout_ms--) {
        usleep(1000);
        if (!(adif_rd(ADIF_REG_CAP_STAT) & 1U))
            return XST_SUCCESS;
    }
    return XST_FAILURE;
}

static int32_t sx16(u32 v)
{
    return (int32_t)(int16_t)(v & 0xFFFFU);
}

void lsdr_adif_cap_read(uint32_t idx, lsdr_iq_t *s)
{
    u32 w0 = lsdr_rd(LSDR_ADIF_CAP_BASE + 8U * idx);
    u32 w1 = lsdr_rd(LSDR_ADIF_CAP_BASE + 8U * idx + 4U);
    s->i1 = sx16(w0 >> 16); s->q1 = sx16(w0);
    s->i2 = sx16(w1 >> 16); s->q2 = sx16(w1);
}

/* ------------------------------------------------------------------------ */
/* Tuning                                                                    */
/* ------------------------------------------------------------------------ */

static int link_ok(void)
{
    u32 st = adif_rd(ADIF_REG_STATUS);
    int r1 = (int)(adif_rd(ADIF_REG_CTRL) & 1U);

    if (!(st & ADIF_ST_DCLK) || !(st & ADIF_ST_SAMPLES) || (st & ADIF_ST_FRAME_ERR))
        return 0;
    if (st & ADIF_ST_PN1_ERR)
        return 0;
    if (!r1 && (st & ADIF_ST_PN2_ERR))
        return 0;
    return 1;
}

/*
 * Scansione 16x16 del registro 'reg' (bit [7:4] = ritardo clock, [3:0] = ritardo dati).
 * ok[c][d] = 1 se per 2 ms non c'è nessun errore. Restituisce 0 se esiste una zona valida
 * e imposta best_c e best_d al punto più lontano da qualunque punto non valido.
 */
static int scan_delays(uint16_t reg, int *best_c, int *best_d)
{
    static unsigned char ok[16][16];
    int c, d, nok = 0, bc = -1, bd = -1, bdist = -1;

    for (c = 0; c < 16; c++) {
        for (d = 0; d < 16; d++) {
            lsdr_ad9363_reg_write(reg, (uint8_t)((c << 4) | d));
            usleep(100);
            lsdr_adif_clear();
            usleep(2000);
            ok[c][d] = (unsigned char)link_ok();
            nok += ok[c][d];
        }
    }

    xil_printf("        dati: 0 1 2 3 4 5 6 7 8 9 A B C D E F\r\n");
    for (c = 0; c < 16; c++) {
        xil_printf("  clock %X:     ", c);
        for (d = 0; d < 16; d++)
            xil_printf("%c ", ok[c][d] ? '#' : '.');
        xil_printf("\r\n");
    }

    if (nok == 0)
        return XST_FAILURE;

    /* distanza (Chebyshev) dal punto non valido più vicino; i bordi della griglia contano come non validi */
    for (c = 0; c < 16; c++) {
        for (d = 0; d < 16; d++) {
            int dist, cc, dd;
            if (!ok[c][d]) continue;
            dist = c + 1;
            if (15 - c + 1 < dist) dist = 15 - c + 1;
            if (d + 1 < dist) dist = d + 1;
            if (15 - d + 1 < dist) dist = 15 - d + 1;
            for (cc = 0; cc < 16; cc++) {
                for (dd = 0; dd < 16; dd++) {
                    int dc, dd2, m;
                    if (ok[cc][dd]) continue;
                    dc  = (cc > c) ? cc - c : c - cc;
                    dd2 = (dd > d) ? dd - d : d - dd;
                    m = (dc > dd2) ? dc : dd2;
                    if (m < dist) dist = m;
                }
            }
            if (dist > bdist) { bdist = dist; bc = c; bd = d; }
        }
    }
    *best_c = bc;
    *best_d = bd;
    xil_printf("  punti validi: %d/256, scelto clock=%X dati=%X (margine %d)\r\n", nok, bc, bd, bdist);
    return XST_SUCCESS;
}

int lsdr_adif_tune_rx(void)
{
    int c = 0, d = 0, ret;
    uint8_t old = 0;

    if (!lsdr_ad9363_ready()) return XST_DEVICE_NOT_FOUND;
    lsdr_ad9363_reg_read(AD_REG_RX_CLK_DATA_DELAY, &old);

    xil_printf("Tuning RX (BIST PRBS del chip, registro 0x006)\r\n");
    ret = lsdr_ad9363_bist_prbs(1);
    if (ret != 0) return ret;
    lsdr_adif_clear();

    ret = scan_delays(AD_REG_RX_CLK_DATA_DELAY, &c, &d);
    lsdr_ad9363_bist_prbs(0);
    if (ret != XST_SUCCESS) {
        lsdr_ad9363_reg_write(AD_REG_RX_CLK_DATA_DELAY, old);
        xil_printf("  nessuna combinazione valida, ripristinato 0x006=%02X\r\n", old);
        return ret;
    }
    lsdr_ad9363_reg_write(AD_REG_RX_CLK_DATA_DELAY, (uint8_t)((c << 4) | d));
    lsdr_adif_clear();
    return XST_SUCCESS;
}

int lsdr_adif_tune_tx(void)
{
    int c = 0, d = 0, ret;
    uint8_t old = 0;
    uint32_t old_ctrl;
    lsdr_ad_status_t st;

    if (!lsdr_ad9363_ready()) return XST_DEVICE_NOT_FOUND;
    if (!lsdr_ad9363_is_fdd()) {
        xil_printf("  il chip e' in modo solo RX: reinizializzare con FDD (comando 'I', duplex 1)\r\n");
        return XST_NO_FEATURE;
    }
    lsdr_ad9363_status(&st);
    lsdr_ad9363_reg_read(AD_REG_TX_CLK_DATA_DELAY, &old);
    old_ctrl = adif_rd(ADIF_REG_CTRL);

    xil_printf("Tuning TX (PRBS dal PL, loopback digitale del chip, registro 0x007)\r\n");
    xil_printf("  (fare prima il tuning RX)\r\n");
    lsdr_ad9363_set_ensm(LSDR_ENSM_FDD);
    ret = lsdr_ad9363_bist_loopback(1);
    if (ret != 0) { lsdr_ad9363_set_ensm(st.ensm); return ret; }
    lsdr_adif_set_tx_src(ADIF_TX_PRBS);
    lsdr_adif_clear();

    ret = scan_delays(AD_REG_TX_CLK_DATA_DELAY, &c, &d);
    lsdr_ad9363_bist_loopback(0);
    adif_wr(ADIF_REG_CTRL, old_ctrl);
    lsdr_ad9363_set_ensm(st.ensm);
    if (ret != XST_SUCCESS) {
        lsdr_ad9363_reg_write(AD_REG_TX_CLK_DATA_DELAY, old);
        xil_printf("  nessuna combinazione valida, ripristinato 0x007=%02X\r\n", old);
        return ret;
    }
    lsdr_ad9363_reg_write(AD_REG_TX_CLK_DATA_DELAY, (uint8_t)((c << 4) | d));
    lsdr_adif_clear();
    return XST_SUCCESS;
}
