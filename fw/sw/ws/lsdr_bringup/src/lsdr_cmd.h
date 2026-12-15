/*
 * lsdr_cmd.h - comandi dal PC su UDP (porta 50000), protocollo versione 3.
 *
 * Una richiesta per datagramma, little endian:
 *   richiesta: u16 magic 0x534C | u8 cmd | u8 seq | u32 addr | u32 count | payload
 *   risposta : u16 magic 0x534C | u8 cmd | u8 seq | u32 status | u32 nbytes | payload
 * addr = offset in byte nella finestra PL (base 0x43C00000, 512 KB) per i comandi 0x1x;
 * per i comandi AD9363 (0x3x) e' il canale o il registro, gli argomenti stanno nel payload.
 *
 * Ritrasmissioni: il PC ripete la stessa richiesta (stesso seq) se la risposta non arriva;
 * il firmware riconosce il duplicato (stesso mittente, stessi byte) e rimanda la risposta
 * gia' calcolata senza rieseguire il comando.
 */
#ifndef LSDR_CMD_H
#define LSDR_CMD_H

#include <stdint.h>
#include "lsdr_net.h"

#define LSDR_CMD_PORT           50000U
#define LSDR_CMD_MAGIC          0x534CU
#define LSDR_CMD_HDR            12U
#define LSDR_CMD_PROTO_VER      3U
#define LSDR_CMD_INFO_MAGIC     0x5244534CU     /* "LSDR" */
#define LSDR_CMD_WINDOW         0x80000U        /* finestra PL 512 KB */
#define LSDR_CMD_MAX_DGRAM      NET_UDP_MAX     /* 1472 */
#define LSDR_CMD_MAX_RD_WORDS   360U            /* 12 + 1440 byte */
#define LSDR_CMD_MAX_WR_WORDS   365U            /* 12 + 1460 byte */
#define LSDR_CMD_MAX_PING       (LSDR_CMD_MAX_DGRAM - LSDR_CMD_HDR)

/* generali */
#define LSDR_CMD_PING            0x01   /* count = byte di payload, eco */
#define LSDR_CMD_INFO            0x02   /* 8 parole: magic, proto, maxrd, window, maxwr, fw, PL ver, PL build */
#define LSDR_CMD_STATS           0x03   /* 8 parole: richieste, duplicati, errori, frame RX, UDP RX, UDP TX, coda TX piena, ping */
#define LSDR_CMD_MAP             0x04   /* mappa dei blocchi del PL: n, poi n voci da 7 parole: offset, dimensione,
                                           tipo (1 registri, 2 memoria), etichetta, e per le pagine di registri
                                           ID, VERSION, CAPS letti dalla pagina (0 per le memorie);
                                           NOTREADY se il PL non ha la mappa (lsdr_base < 0.4) */
#define LSDR_CMD_MAP_MAX         16U
/* registri PL */
#define LSDR_CMD_REG_READ        0x10   /* count parole, indirizzi crescenti */
#define LSDR_CMD_REG_WRITE       0x11   /* count parole nel payload */
#define LSDR_CMD_REG_READ_FIXED  0x12   /* count letture dello stesso indirizzo */
#define LSDR_CMD_REG_WRITE_FIXED 0x13   /* count scritture allo stesso indirizzo */
/* streaming su UDP (lsdr_strnet.h): i datagrammi partono dalla porta 50001 verso l'IP del mittente */
#define LSDR_CMD_STREAM_START    0x20   /* payload: CTRL (come STR_REG_CTRL), TR_DECIM, sorgente router,
                                           porta UDP di destinazione (0 = porta del mittente) */
#define LSDR_CMD_STREAM_STOP     0x21
#define LSDR_CMD_STREAM_STATUS   0x22   /* LSDR_CMD_STREAM_STATUS_WORDS parole */
#define LSDR_CMD_STREAM_STATUS_WORDS 16U
/* dati TX su UDP 50002 (lsdr_txnet.h) */
#define LSDR_CMD_TX_STATUS       0x40   /* LSDR_CMD_TX_STATUS_WORDS parole: pkts, bytes, bad, gaps, overflow, last_seq,
                                           queued, PROD, CONS, DMA_STATUS, DMA_CTRL, TX_STATUS */
#define LSDR_CMD_TX_STATUS_WORDS 12U
/* flash QSPI (lsdr_qspi.h): per scrivere BOOT.BIN con la scheda in boot QSPI */
#define LSDR_CMD_QSPI_INFO       0x50   /* 3 parole: ID JEDEC, capacita', registro di stato */
#define LSDR_CMD_QSPI_ERASE      0x51   /* addr = offset, count = byte (multipli di 64 KB), payload: u32 chiave "ERAS" */
#define LSDR_CMD_QSPI_READ       0x52   /* addr = offset, count = byte (<= 1024) -> dati */
#define LSDR_CMD_QSPI_WRITE      0x53   /* addr = offset, count = byte (<= 1024), payload: u32 chiave "WRIT" + dati;
                                           rilegge e confronta prima di rispondere */
#define LSDR_CMD_QSPI_CRC        0x54   /* addr = offset, count = byte -> u32 CRC-32 (zlib) del contenuto */
/* AD9363 e interfaccia LVDS */
#define LSDR_CMD_AD_INIT         0x30   /* addr = modo (0 AD9363, 1 esteso), count = fdd (0/1) */
#define LSDR_CMD_AD_RX_LO        0x31   /* payload u64 Hz */
#define LSDR_CMD_AD_TX_LO        0x32   /* payload u64 Hz */
#define LSDR_CMD_AD_RATE         0x33   /* payload u32 Hz (RX e TX) */
#define LSDR_CMD_AD_RX_BW        0x34   /* payload u32 Hz */
#define LSDR_CMD_AD_TX_BW        0x35   /* payload u32 Hz */
#define LSDR_CMD_AD_GC_MODE      0x36   /* addr = canale, payload u32 modo */
#define LSDR_CMD_AD_RX_GAIN      0x37   /* addr = canale, payload s32 dB */
#define LSDR_CMD_AD_TX_ATTEN     0x38   /* addr = canale, payload u32 milli-dB */
#define LSDR_CMD_AD_STATUS       0x39   /* risposta: LSDR_CMD_AD_STATUS_WORDS parole */
#define LSDR_CMD_AD_SPI_READ     0x3A   /* addr = registro, risposta u32 */
#define LSDR_CMD_AD_SPI_WRITE    0x3B   /* addr = registro, payload u32 (8 bit) */
#define LSDR_CMD_LVDS_TUNE       0x3C   /* addr = 0 RX, 1 TX */

#define LSDR_CMD_AD_STATUS_WORDS 21U

/* stato */
#define LSDR_CMD_ST_OK           0U
#define LSDR_CMD_ST_BADCMD       1U
#define LSDR_CMD_ST_BADADDR      2U
#define LSDR_CMD_ST_BADLEN       3U
#define LSDR_CMD_ST_BADMAGIC     4U
#define LSDR_CMD_ST_BUSY         5U
#define LSDR_CMD_ST_FAIL         6U     /* payload: u32 codice di errore del driver */
#define LSDR_CMD_ST_NOTREADY     7U     /* AD9363 non inizializzato */
#define LSDR_CMD_ST_BADARG       8U

typedef struct {
    uint32_t requests;      /* richieste eseguite */
    uint32_t duplicates;    /* ritrasmissioni servite dalla risposta memorizzata */
    uint32_t errors;        /* risposte con stato diverso da OK */
    uint32_t last_cmd;
    uint32_t last_ip;
} lsdr_cmd_stats_t;

/* esegue una richiesta e scrive la risposta in rsp (almeno LSDR_CMD_MAX_DGRAM byte);
   restituisce la lunghezza della risposta */
uint32_t lsdr_cmd_exec(const uint8_t *req, uint32_t len, uint8_t *rsp, const net_peer_t *src);

/* server UDP: registra la porta sullo stack */
void lsdr_cmd_start(void);
const lsdr_cmd_stats_t *lsdr_cmd_get_stats(void);

#endif
