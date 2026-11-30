/*
 * lsdr_hw.h — accesso a basso livello alle periferiche nel PL
 */
#ifndef LSDR_HW_H
#define LSDR_HW_H

#include "xil_types.h"

typedef struct {
    u32 cnt40;      /* cicli 40 MHz nell'ultimo gate      */
    u32 cnt10;      /* cicli 10 MHz nell'ultimo gate      */
    u32 gate;       /* durata gate in cicli di FCLK0      */
    u32 pps_period; /* cicli 40 MHz tra gli ultimi 2 PPS  */
    u32 pps_count;
    int pps_valid;
} lsdr_freq_t;

int  lsdr_hw_probe(u32 *version, u32 *build);
void lsdr_led_set(u32 mask);

void lsdr_ad_ctrl_set(u32 val);
u32  lsdr_ad_ctrl_get(void);
u32  lsdr_ad_ctrl_out(void);
void lsdr_ad_reset(void);

int  ad9363_spi_write(u16 addr, u8 val);
int  ad9363_spi_read(u16 addr, u8 *val);

int  lsdr_dac_write(u8 value, u8 pd);
u32  lsdr_dac_get(void);

int  lsdr_freq_measure(lsdr_freq_t *f, u32 timeout_ms);

#endif
