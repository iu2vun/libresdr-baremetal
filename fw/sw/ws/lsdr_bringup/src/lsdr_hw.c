/*
 * lsdr_hw.c — accesso a basso livello alle periferiche nel PL
 */
#include "lsdr_hw.h"
#include "lsdr_regs.h"
#include "sleep.h"
#include "xstatus.h"

#define SPI_TIMEOUT_US  1000U

int lsdr_hw_probe(u32 *version, u32 *build)
{
    if (lsdr_rd(LSDR_REG_ID) != LSDR_ID_MAGIC)
        return XST_FAILURE;

    lsdr_wr(LSDR_REG_SCRATCH, 0xA5A55A5AU);
    if (lsdr_rd(LSDR_REG_SCRATCH) != 0xA5A55A5AU)
        return XST_FAILURE;
    lsdr_wr(LSDR_REG_SCRATCH, 0);

    if (version) *version = lsdr_rd(LSDR_REG_VERSION);
    if (build)   *build   = lsdr_rd(LSDR_REG_BUILD);
    return XST_SUCCESS;
}

void lsdr_led_set(u32 mask)
{
    lsdr_wr(LSDR_REG_LED, mask & 0x3U);
}

/* ------------------------------------------------------------------------ */
/* AD9363: pin di controllo                                                  */
/* ------------------------------------------------------------------------ */

void lsdr_ad_ctrl_set(u32 val)  { lsdr_wr(LSDR_REG_AD_CTRL, val); }
u32  lsdr_ad_ctrl_get(void)     { return lsdr_rd(LSDR_REG_AD_CTRL); }
u32  lsdr_ad_ctrl_out(void)     { return lsdr_rd(LSDR_REG_AD_CTRL_OUT) & 0xFFU; }

/* Reset hardware: RESETB basso >= 1 us, poi alto; ENABLE e TXNRX bassi. */
void lsdr_ad_reset(void)
{
    u32 c = lsdr_ad_ctrl_get() & ~(LSDR_AD_RESETB | LSDR_AD_ENABLE | LSDR_AD_TXNRX);
    lsdr_ad_ctrl_set(c);
    usleep(10);
    lsdr_ad_ctrl_set(c | LSDR_AD_RESETB);
    usleep(1000);
}

/* ------------------------------------------------------------------------ */
/* AD9363: SPI                                                               */
/* Istruzione: [15] W/R#, [14:12] n. byte - 1, [9:0] indirizzo              */
/* ------------------------------------------------------------------------ */

static int ad_spi_wait(void)
{
    u32 t;
    for (t = 0; t < SPI_TIMEOUT_US; t++) {
        if ((lsdr_rd(LSDR_REG_AD_SPI_STAT) & 1U) == 0)
            return XST_SUCCESS;
        usleep(1);
    }
    return XST_FAILURE;
}

static int ad_spi_xfer(u16 instr, u8 data, u8 *rx)
{
    if (ad_spi_wait() != XST_SUCCESS)
        return XST_FAILURE;

    lsdr_wr(LSDR_REG_AD_SPI_XFER, ((u32)instr << 8) | data);

    if (ad_spi_wait() != XST_SUCCESS)
        return XST_FAILURE;

    if (rx)
        *rx = (u8)(lsdr_rd(LSDR_REG_AD_SPI_STAT) >> 8);
    return XST_SUCCESS;
}

int ad9363_spi_write(u16 addr, u8 val)
{
    return ad_spi_xfer((u16)(0x8000U | (addr & 0x3FFU)), val, NULL);
}

int ad9363_spi_read(u16 addr, u8 *val)
{
    return ad_spi_xfer((u16)(addr & 0x3FFU), 0, val);
}

/* ------------------------------------------------------------------------ */
/* DAC5311 tuning VCTCXO                                                     */
/* ------------------------------------------------------------------------ */

int lsdr_dac_write(u8 value, u8 pd)
{
    u32 t;

    for (t = 0; t < SPI_TIMEOUT_US; t++) {
        if ((lsdr_rd(LSDR_REG_DAC_VCTCXO) & 0x80000000U) == 0)
            break;
        usleep(1);
    }
    if (t == SPI_TIMEOUT_US)
        return XST_FAILURE;

    lsdr_wr(LSDR_REG_DAC_VCTCXO, ((u32)(pd & 0x3U) << 8) | value);
    return XST_SUCCESS;
}

u32 lsdr_dac_get(void)
{
    return lsdr_rd(LSDR_REG_DAC_VCTCXO) & 0x3FFU;
}

/* ------------------------------------------------------------------------ */
/* Frequenzimetro: attende la conclusione di un gate completo               */
/* ------------------------------------------------------------------------ */

int lsdr_freq_measure(lsdr_freq_t *f, u32 timeout_ms)
{
    u32 seq0 = lsdr_rd(LSDR_REG_FREQ_SEQ);
    u32 seq1 = seq0;
    u32 t;

    /* serve un gate intero dopo la richiesta: attende 2 incrementi */
    for (t = 0; t < timeout_ms; t++) {
        seq1 = lsdr_rd(LSDR_REG_FREQ_SEQ);
        if (seq1 - seq0 >= 2U)
            break;
        usleep(1000);
    }
    if (seq1 - seq0 < 2U)
        return XST_FAILURE;

    f->cnt40      = lsdr_rd(LSDR_REG_FREQ_CNT40);
    f->cnt10      = lsdr_rd(LSDR_REG_FREQ_CNT10);
    f->gate       = lsdr_rd(LSDR_REG_FREQ_GATE);
    f->pps_period = lsdr_rd(LSDR_REG_PPS_PERIOD);
    f->pps_count  = lsdr_rd(LSDR_REG_PPS_COUNT);
    f->pps_valid  = (int)(lsdr_rd(LSDR_REG_PPS_STAT) & 1U);
    return XST_SUCCESS;
}
