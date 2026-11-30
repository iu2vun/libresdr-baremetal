/*
 * board_i2c.c — bus I2C EXP (PS I2C0 via EMIO): AD7291 x2, AT24C02
 */
#include "board_i2c.h"
#include "xiicps.h"
#include "xparameters.h"
#include "xstatus.h"
#include "sleep.h"

#define AD7291_REG_COMMAND   0x00U
#define AD7291_REG_VOLTAGE   0x01U
#define AD7291_REG_TSENSE    0x02U

#define AD7291_CMD_RESET     (1U << 1)
#define AD7291_CMD_NOISE_DLY (1U << 5)
#define AD7291_CMD_TSENSE    (1U << 7)
#define AD7291_CMD_CH(n)     (1U << (15 - (n)))

#define AD7291_VREF_MV       2500U

static XIicPs iic;
static int    iic_ready;

static int bus_wait_idle(void)
{
    u32 t;
    for (t = 0; t < 10000U; t++) {
        if (!XIicPs_BusIsBusy(&iic))
            return XST_SUCCESS;
        usleep(1);
    }
    return XST_FAILURE;
}

int i2c_init(u32 hz)
{
    XIicPs_Config *cfg = XIicPs_LookupConfig(XPAR_XIICPS_0_DEVICE_ID);
    if (cfg == NULL)
        return XST_FAILURE;
    if (XIicPs_CfgInitialize(&iic, cfg, cfg->BaseAddress) != XST_SUCCESS)
        return XST_FAILURE;
    XIicPs_Reset(&iic);
    if (XIicPs_SetSClk(&iic, hz) != XST_SUCCESS)
        return XST_FAILURE;
    iic_ready = 1;
    return XST_SUCCESS;
}

int i2c_probe(u8 addr)
{
    u8 b;
    if (!iic_ready || bus_wait_idle() != XST_SUCCESS)
        return XST_FAILURE;
    return XIicPs_MasterRecvPolled(&iic, &b, 1, addr);
}

int i2c_scan(u8 *found, int max)
{
    int n = 0;
    u8 a;
    for (a = 0x08; a <= 0x77 && n < max; a++) {
        if (i2c_probe(a) == XST_SUCCESS)
            found[n++] = a;
    }
    return n;
}

static int reg_write16(u8 addr, u8 reg, u16 val)
{
    u8 b[3] = { reg, (u8)(val >> 8), (u8)val };
    if (bus_wait_idle() != XST_SUCCESS)
        return XST_FAILURE;
    return XIicPs_MasterSendPolled(&iic, b, 3, addr);
}

static int reg_read16(u8 addr, u8 reg, u16 *val)
{
    u8 b[2];
    if (bus_wait_idle() != XST_SUCCESS)
        return XST_FAILURE;
    if (XIicPs_MasterSendPolled(&iic, &reg, 1, addr) != XST_SUCCESS)
        return XST_FAILURE;
    if (bus_wait_idle() != XST_SUCCESS)
        return XST_FAILURE;
    if (XIicPs_MasterRecvPolled(&iic, b, 2, addr) != XST_SUCCESS)
        return XST_FAILURE;
    *val = (u16)((b[0] << 8) | b[1]);
    return XST_SUCCESS;
}

int ad7291_init(u8 addr)
{
    if (reg_write16(addr, AD7291_REG_COMMAND, AD7291_CMD_RESET) != XST_SUCCESS)
        return XST_FAILURE;
    usleep(1000);
    return reg_write16(addr, AD7291_REG_COMMAND,
                       AD7291_CMD_NOISE_DLY | AD7291_CMD_TSENSE);
}

int ad7291_read_mv(u8 addr, int ch, u32 *mv)
{
    u16 raw;

    if (ch < 0 || ch >= AD7291_NCH)
        return XST_INVALID_PARAM;
    if (reg_write16(addr, AD7291_REG_COMMAND,
                    AD7291_CMD_NOISE_DLY | AD7291_CMD_TSENSE | AD7291_CMD_CH(ch)) != XST_SUCCESS)
        return XST_FAILURE;
    if (reg_read16(addr, AD7291_REG_VOLTAGE, &raw) != XST_SUCCESS)
        return XST_FAILURE;
    if (((raw >> 12) & 0xFU) != (u32)ch)
        return XST_FAILURE;

    *mv = ((u32)(raw & 0x0FFFU) * AD7291_VREF_MV) / 4096U;
    return XST_SUCCESS;
}

int ad7291_read_temp(u8 addr, s32 *mdeg)
{
    u16 raw;
    s32 v;

    if (reg_read16(addr, AD7291_REG_TSENSE, &raw) != XST_SUCCESS)
        return XST_FAILURE;
    v = (s32)(raw & 0x0FFFU);
    if (v & 0x800)
        v -= 0x1000;
    *mdeg = v * 250;
    return XST_SUCCESS;
}
