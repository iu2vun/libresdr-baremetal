/*
 * board_i2c.h — bus I2C EXP (PS I2C0 via EMIO): AD7291 x2, AT24C02
 */
#ifndef BOARD_I2C_H
#define BOARD_I2C_H

#include "xil_types.h"

#define AD7291_NCH  8

int  i2c_init(u32 hz);
int  i2c_probe(u8 addr);
int  i2c_scan(u8 *found, int max);

int  ad7291_init(u8 addr);
int  ad7291_read_mv(u8 addr, int ch, u32 *mv);      /* tensione al pin VINx */
int  ad7291_read_temp(u8 addr, s32 *mdeg);          /* milligradi C         */

#endif
