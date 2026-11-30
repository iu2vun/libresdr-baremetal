/*
 * app_config.h — configurazione di compilazione del driver ADI no-OS AD9361
 * per LibreSDR bare-metal.
 *
 * Il tipo di dispositivo effettivo (AD9361 esteso / AD9363A) si sceglie a
 * runtime con dev_sel in lsdr_ad9363_init(); qui serve solo la famiglia a
 * due canali (non AD9364).
 */
#ifndef CONFIG_H_
#define CONFIG_H_

#define HAVE_SPLIT_GAIN_TABLE   1

#define AD9361_DEVICE           1
#define AD9364_DEVICE           0
#define AD9363A_DEVICE          0

/* Nessun core axi_ad9361 nel PL: l'interfaccia dati LVDS è custom */
#define AXI_ADC_NOT_PRESENT

/* Errori e avvisi del driver sulla console */
#define HAVE_VERBOSE_MESSAGES

#endif
