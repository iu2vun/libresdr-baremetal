/*
 * lsdr_noos_plat.h — piattaforma no-OS per LibreSDR bare-metal:
 * SPI e GPIO dell'AD9363 attraverso il blocco PL lsdr_base.
 */
#ifndef LSDR_NOOS_PLAT_H
#define LSDR_NOOS_PLAT_H

#include <stdint.h>
#include "no_os_spi.h"
#include "no_os_gpio.h"

/* Numerazione GPIO virtuali verso i pin dell'AD9363 (registro AD_CTRL) */
#define LSDR_GPIO_AD_RESETB     0
#define LSDR_GPIO_AD_SYNC_IN    1

extern volatile uint32_t lsdr_spi_fail_at;
extern volatile uint32_t lsdr_spi_count;

extern const struct no_os_spi_platform_ops  lsdr_spi_ops;
extern const struct no_os_gpio_platform_ops lsdr_gpio_ops;

#endif
