/*
 * board_ps.h — periferiche PS: GPIO MIO, PHY Ethernet (MDIO), XADC
 */
#ifndef BOARD_PS_H
#define BOARD_PS_H

#include "xil_types.h"

#define MIO_ETH_RESETN  9
#define MIO_DFU_KEY     12

typedef struct {
    s32 temp_mc;        /* temperatura die, milligradi C */
    u32 vccint_mv;
    u32 vccaux_mv;
    u32 vccbram_mv;
    u32 vccpint_mv;
    u32 vccpaux_mv;
    u32 vccoddr_mv;
} xadc_meas_t;

int  gpio_init(void);
int  dfu_key_pressed(void);

void phy_reset(void);
int  mdio_init(void);
int  mdio_read(u32 phy, u32 reg, u16 *val);
int  mdio_write(u32 phy, u32 reg, u16 val);
int  phy_find(u32 *phy_addr, u32 *id);

int  xadc_init(void);
int  xadc_read(xadc_meas_t *m);

#endif
