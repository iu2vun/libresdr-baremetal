/*
 * board_ps.c — periferiche PS: GPIO MIO, PHY Ethernet (MDIO), XADC
 */
#include "board_ps.h"
#include "xgpiops.h"
#include "xemacps.h"
#include "xadcps.h"
#include "xparameters.h"
#include "xstatus.h"
#include "sleep.h"

static XGpioPs gpio;
static XEmacPs emac;
static XAdcPs  xadc;

/* ------------------------------------------------------------------------ */
/* GPIO MIO                                                                  */
/* ------------------------------------------------------------------------ */

int gpio_init(void)
{
    XGpioPs_Config *cfg = XGpioPs_LookupConfig(XPAR_XGPIOPS_0_DEVICE_ID);
    if (cfg == NULL)
        return XST_FAILURE;
    if (XGpioPs_CfgInitialize(&gpio, cfg, cfg->BaseAddr) != XST_SUCCESS)
        return XST_FAILURE;

    XGpioPs_SetDirectionPin(&gpio, MIO_ETH_RESETN, 1);
    XGpioPs_SetOutputEnablePin(&gpio, MIO_ETH_RESETN, 1);
    XGpioPs_WritePin(&gpio, MIO_ETH_RESETN, 1);

    XGpioPs_SetDirectionPin(&gpio, MIO_DFU_KEY, 0);
    return XST_SUCCESS;
}

int dfu_key_pressed(void)
{
    return XGpioPs_ReadPin(&gpio, MIO_DFU_KEY) == 0;
}

/* RTL8211E: reset basso >= 10 ms, accesso MDIO dopo >= 30 ms */
void phy_reset(void)
{
    XGpioPs_WritePin(&gpio, MIO_ETH_RESETN, 0);
    usleep(20000);
    XGpioPs_WritePin(&gpio, MIO_ETH_RESETN, 1);
    usleep(50000);
}

/* ------------------------------------------------------------------------ */
/* MDIO                                                                      */
/* ------------------------------------------------------------------------ */

int mdio_init(void)
{
    u32 nwctrl;
    XEmacPs_Config *cfg = XEmacPs_LookupConfig(XPAR_XEMACPS_0_DEVICE_ID);
    if (cfg == NULL)
        return XST_FAILURE;
    if (XEmacPs_CfgInitialize(&emac, cfg, cfg->BaseAddress) != XST_SUCCESS)
        return XST_FAILURE;

    XEmacPs_SetMdioDivisor(&emac, MDC_DIV_224);
    nwctrl = XEmacPs_ReadReg(cfg->BaseAddress, XEMACPS_NWCTRL_OFFSET);
    XEmacPs_WriteReg(cfg->BaseAddress, XEMACPS_NWCTRL_OFFSET,
                     nwctrl | XEMACPS_NWCTRL_MDEN_MASK);
    return XST_SUCCESS;
}

int mdio_read(u32 phy, u32 reg, u16 *val)
{
    return XEmacPs_PhyRead(&emac, phy, reg, val);
}

int mdio_write(u32 phy, u32 reg, u16 val)
{
    return XEmacPs_PhyWrite(&emac, phy, reg, val);
}

int phy_find(u32 *phy_addr, u32 *id)
{
    u32 a;
    u16 id1, id2;

    for (a = 0; a < 32; a++) {
        if (mdio_read(a, 2, &id1) != XST_SUCCESS)
            continue;
        if (id1 == 0x0000 || id1 == 0xFFFF)
            continue;
        if (mdio_read(a, 3, &id2) != XST_SUCCESS)
            continue;
        *phy_addr = a;
        *id = ((u32)id1 << 16) | id2;
        return XST_SUCCESS;
    }
    return XST_FAILURE;
}

/* ------------------------------------------------------------------------ */
/* XADC (via DevC)                                                           */
/* ------------------------------------------------------------------------ */

int xadc_init(void)
{
    XAdcPs_Config *cfg = XAdcPs_LookupConfig(XPAR_XADCPS_0_DEVICE_ID);
    if (cfg == NULL)
        return XST_FAILURE;
    if (XAdcPs_CfgInitialize(&xadc, cfg, cfg->BaseAddress) != XST_SUCCESS)
        return XST_FAILURE;

    XAdcPs_SetSequencerMode(&xadc, XADCPS_SEQ_MODE_SAFE);
    XAdcPs_SetAlarmEnables(&xadc, 0);
    if (XAdcPs_SetSeqChEnables(&xadc,
            XADCPS_SEQ_CH_TEMP   | XADCPS_SEQ_CH_VCCINT  | XADCPS_SEQ_CH_VCCAUX |
            XADCPS_SEQ_CH_VBRAM  | XADCPS_SEQ_CH_VCCPINT | XADCPS_SEQ_CH_VCCPAUX |
            XADCPS_SEQ_CH_VCCPDRO) != XST_SUCCESS)
        return XST_FAILURE;
    XAdcPs_SetSequencerMode(&xadc, XADCPS_SEQ_MODE_CONTINPASS);
    usleep(10000);
    return XST_SUCCESS;
}

/* codice a 12 bit nei bit [15:4] */
static u32 supply_mv(u8 ch)
{
    u32 code = XAdcPs_GetAdcData(&xadc, ch) >> 4;
    return (code * 3000U) / 4096U;
}

int xadc_read(xadc_meas_t *m)
{
    u32 code = XAdcPs_GetAdcData(&xadc, XADCPS_CH_TEMP) >> 4;

    /* T = code * 503.975 / 4096 - 273.15 */
    m->temp_mc    = (s32)((code * 503975U) / 4096U) - 273150;
    m->vccint_mv  = supply_mv(XADCPS_CH_VCCINT);
    m->vccaux_mv  = supply_mv(XADCPS_CH_VCCAUX);
    m->vccbram_mv = supply_mv(XADCPS_CH_VBRAM);
    m->vccpint_mv = supply_mv(XADCPS_CH_VCCPINT);
    m->vccpaux_mv = supply_mv(XADCPS_CH_VCCPAUX);
    m->vccoddr_mv = supply_mv(XADCPS_CH_VCCPDRO);
    return XST_SUCCESS;
}
