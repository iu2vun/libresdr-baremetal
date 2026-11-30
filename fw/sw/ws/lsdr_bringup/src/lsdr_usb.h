/*
 * lsdr_usb.h - canale USB OTG (device) verso il PC
 *
 * Dispositivo vendor-specific, 1 interfaccia, EP1 bulk OUT (0x01) e
 * bulk IN (0x81) per i comandi, EP2 bulk IN (0x82) per lo streaming, 512 byte high-speed. WinUSB si lega da solo
 * (MS OS 1.0 compat ID + DeviceInterfaceGUID).
 */
#ifndef LSDR_USB_H
#define LSDR_USB_H

#include "xil_types.h"

#define LSDR_USB_VID  0x1209u   /* pid.codes: PID 0x0001 = test */
#define LSDR_USB_PID  0x0001u


/* ---- Protocollo bulk (little endian) ----
 * Richiesta (host->dev, un solo trasferimento <= 512 byte):
 *   u16 magic 0x534C | u8 cmd | u8 seq | u32 addr | u32 count | payload
 * Risposta (dev->host):
 *   u16 magic 0x534C | u8 cmd | u8 seq | u32 status | u32 nbytes | payload
 * addr = offset in byte nella finestra PL (base 0x43C00000, 256 KB).
 */
#define LSDR_USB_MAGIC          0x534Cu
#define LSDR_USB_HDR            12u
#define LSDR_USB_WINDOW         0x80000u    /* finestra PL 512 KB */
#define LSDR_USB_MAX_RD_WORDS   2048u       /* 8 KB per lettura  */
#define LSDR_USB_MAX_WR_WORDS   120u        /* richiesta <= 512 B */
#define LSDR_USB_PROTO_VER      2u          /* 2: streaming su EP2 */
#define LSDR_USB_INFO_MAGIC     0x5244534Cu /* "LSDR" */

#define LSDR_USB_CMD_PING            0x01   /* count = byte di payload, eco */
#define LSDR_USB_CMD_INFO            0x02   /* 5 parole: magic, ver, maxrd, window, maxwr */
#define LSDR_USB_CMD_REG_READ        0x10   /* count parole, indirizzi crescenti */
#define LSDR_USB_CMD_REG_WRITE       0x11   /* count parole nel payload */
#define LSDR_USB_CMD_REG_READ_FIXED  0x12   /* count letture dello stesso indirizzo (FIFO) */
#define LSDR_USB_CMD_REG_WRITE_FIXED 0x13   /* count scritture allo stesso indirizzo */
/* Streaming: i pacchetti del buffer circolare in DDR (lsdr_stream) escono su EP2 IN cosi' come sono,
 * senza copie; il flusso e' una sequenza continua di pacchetti (intestazione: rtl/lsdr_stream.v). */
#define LSDR_USB_CMD_STREAM_START    0x20   /* count = 3: CTRL (come STR_REG_CTRL), TR_DECIM, sorgente router */
#define LSDR_USB_CMD_STREAM_STOP     0x21   /* ferma il PL; i trasferimenti gia' in coda si completano */
#define LSDR_USB_CMD_STREAM_STATUS   0x22   /* 12 parole, vedi lsdr_usb.c */

#define LSDR_USB_ST_OK          0u
#define LSDR_USB_ST_BADCMD      1u
#define LSDR_USB_ST_BADADDR     2u
#define LSDR_USB_ST_BADLEN      3u
#define LSDR_USB_ST_BADMAGIC    4u
#define LSDR_USB_ST_BUSY        5u          /* trasferimenti dello streaming precedente ancora in coda */
#define LSDR_USB_ST_FAIL        6u          /* avvio dello streaming fallito (DATA_CLK assente?) */

typedef struct {
    u32 setup_cnt;      /* richieste EP0 ricevute              */
    u32 rx_cnt;         /* pacchetti bulk OUT ricevuti         */
    u32 tx_cnt;         /* pacchetti bulk IN inviati           */
    u32 rx_bytes;
    u32 irq_cnt;
    u8  config;         /* configurazione attiva (0 = nessuna) */
    u8  last_req;       /* ultima bRequest standard            */
    u8  last_cmd;       /* ultimo comando bulk                 */
    u32 err_cnt;        /* invii di risposta falliti           */
    u8  speed;          /* 0=FS 1=LS 2=HS (da PORTSC)          */
    u8  connected;      /* CCS da PORTSC                       */
    u32 portsc;
    u32 usbsts;
    u32 st_on;          /* streaming USB attivo                */
    u32 st_sent;        /* byte messi in coda su EP2           */
    u32 st_done;        /* byte trasmessi (= RP del buffer)    */
    u32 st_err;         /* invii falliti su EP2                */
} lsdr_usb_stat_t;

int  lsdr_usb_init(void);                       /* XST_SUCCESS / errore */
void lsdr_usb_poll(void);
void lsdr_usb_debug(u32 *v);                    /* 10 parole di diagnostica (comando 'k') */                       /* da chiamare spesso dal ciclo principale (streaming) */
int  lsdr_usb_running(void);
void lsdr_usb_get_status(lsdr_usb_stat_t *st);

#endif
