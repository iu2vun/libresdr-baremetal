/*
 * lsdr_noos_plat.c — piattaforma no-OS per LibreSDR bare-metal.
 *
 * SPI: il master nel PL esegue transazioni da 24 bit (istruzione + 1 byte).
 * Le transazioni multi-byte del driver ADI (fino a 8 byte, indirizzo
 * decrescente in modo MSB-first) vengono spezzate in transazioni singole
 * sugli indirizzi reg, reg-1, ... — equivalenti per l'AD9361/AD9363.
 *
 * GPIO: RESETB e SYNC_IN sono bit del registro AD_CTRL.
 * Ritardi e tempo: timer globale del Cortex-A9.
 */
#include <errno.h>
#include "lsdr_noos_plat.h"
#include "lsdr_hw.h"
#include "lsdr_regs.h"
#include "no_os_alloc.h"
#include "no_os_delay.h"
#include "sleep.h"
#include "xtime_l.h"
#include "xstatus.h"

/* ------------------------------------------------------------------------ */
/* SPI                                                                       */
/* ------------------------------------------------------------------------ */

/* iniezione guasti per provare i percorsi di errore del driver: la transazione
   numero lsdr_spi_fail_at (contata da lsdr_spi_count) fallisce; 0 = disattivato */
volatile uint32_t lsdr_spi_fail_at = 0;
volatile uint32_t lsdr_spi_count   = 0;

static int32_t lsdr_spi_init(struct no_os_spi_desc **desc,
                             const struct no_os_spi_init_param *param)
{
    struct no_os_spi_desc *d;

    if (!desc || !param)
        return -EINVAL;
    d = no_os_calloc(1, sizeof(*d));
    if (!d)
        return -ENOMEM;

    d->device_id    = param->device_id;
    d->max_speed_hz = param->max_speed_hz;
    d->chip_select  = param->chip_select;
    d->mode         = param->mode;
    d->bit_order    = param->bit_order;
    d->extra        = param->extra;
    *desc = d;
    return 0;
}

static int32_t lsdr_spi_remove(struct no_os_spi_desc *desc)
{
    no_os_free(desc);
    return 0;
}

static int32_t lsdr_spi_write_and_read(struct no_os_spi_desc *desc,
                                       uint8_t *data, uint16_t len)
{
    uint16_t cmd, addr;
    uint32_t cnt, i;
    int      wr;

    (void)desc;
    if (!data || len < 3)
        return -EINVAL;

    lsdr_spi_count++;
    if (lsdr_spi_fail_at != 0U && lsdr_spi_count == lsdr_spi_fail_at)
        return -EIO;        /* guasto iniettato (comando 'X') */

    cmd  = (uint16_t)((data[0] << 8) | data[1]);
    wr   = (cmd & 0x8000U) != 0;
    cnt  = ((cmd >> 12) & 0x7U) + 1U;
    addr = cmd & 0x3FFU;
    if (len != cnt + 2U)
        return -EINVAL;

    for (i = 0; i < cnt; i++) {
        uint16_t a = (uint16_t)((addr - i) & 0x3FFU);
        int st = wr ? ad9363_spi_write(a, data[2 + i])
                    : ad9363_spi_read(a, &data[2 + i]);
        if (st != XST_SUCCESS)
            return -EIO;
    }
    return 0;
}

const struct no_os_spi_platform_ops lsdr_spi_ops = {
    .init           = lsdr_spi_init,
    .write_and_read = lsdr_spi_write_and_read,
    .remove         = lsdr_spi_remove,
};

/* ------------------------------------------------------------------------ */
/* GPIO                                                                      */
/* ------------------------------------------------------------------------ */

static uint32_t gpio_mask(int32_t number)
{
    switch (number) {
    case LSDR_GPIO_AD_RESETB:  return LSDR_AD_RESETB;
    case LSDR_GPIO_AD_SYNC_IN: return LSDR_AD_SYNC_IN;
    default:                   return 0;
    }
}

static int32_t lsdr_gpio_get(struct no_os_gpio_desc **desc,
                             const struct no_os_gpio_init_param *param)
{
    struct no_os_gpio_desc *d;

    if (!desc || !param || !gpio_mask(param->number) )
        return -EINVAL;
    d = no_os_calloc(1, sizeof(*d));
    if (!d)
        return -ENOMEM;
    d->port   = param->port;
    d->number = param->number;
    d->pull   = param->pull;
    d->extra  = param->extra;
    *desc = d;
    return 0;
}

static int32_t lsdr_gpio_remove(struct no_os_gpio_desc *desc)
{
    no_os_free(desc);
    return 0;
}

static int32_t lsdr_gpio_set_value(struct no_os_gpio_desc *desc, uint8_t value)
{
    uint32_t m, c;

    if (!desc)
        return -EINVAL;
    m = gpio_mask(desc->number);
    c = lsdr_ad_ctrl_get();
    lsdr_ad_ctrl_set(value ? (c | m) : (c & ~m));
    return 0;
}

static int32_t lsdr_gpio_get_value(struct no_os_gpio_desc *desc, uint8_t *value)
{
    if (!desc || !value)
        return -EINVAL;
    *value = (lsdr_ad_ctrl_get() & gpio_mask(desc->number)) ? 1 : 0;
    return 0;
}

static int32_t lsdr_gpio_direction_output(struct no_os_gpio_desc *desc, uint8_t value)
{
    return lsdr_gpio_set_value(desc, value);
}

static int32_t lsdr_gpio_direction_input(struct no_os_gpio_desc *desc)
{
    (void)desc;
    return -ENOSYS;     /* pin di sola uscita */
}

static int32_t lsdr_gpio_get_direction(struct no_os_gpio_desc *desc, uint8_t *dir)
{
    (void)desc;
    if (dir)
        *dir = 1;       /* NO_OS_GPIO_OUT */
    return 0;
}

const struct no_os_gpio_platform_ops lsdr_gpio_ops = {
    .gpio_ops_get              = lsdr_gpio_get,
    .gpio_ops_get_optional     = lsdr_gpio_get,
    .gpio_ops_remove           = lsdr_gpio_remove,
    .gpio_ops_direction_input  = lsdr_gpio_direction_input,
    .gpio_ops_direction_output = lsdr_gpio_direction_output,
    .gpio_ops_get_direction    = lsdr_gpio_get_direction,
    .gpio_ops_set_value        = lsdr_gpio_set_value,
    .gpio_ops_get_value        = lsdr_gpio_get_value,
};

/* ------------------------------------------------------------------------ */
/* Ritardi e tempo                                                           */
/* ------------------------------------------------------------------------ */

void no_os_udelay(uint32_t usecs)
{
    usleep(usecs);
}

void no_os_mdelay(uint32_t msecs)
{
    usleep(msecs * 1000U);
}

struct no_os_time no_os_get_time(void)
{
    struct no_os_time t;
    XTime now;
    uint64_t us;

    XTime_GetTime(&now);
    us   = now / (COUNTS_PER_SECOND / 1000000U);
    t.s  = (unsigned int)(us / 1000000U);
    t.us = (unsigned int)(us % 1000000U);
    return t;
}
