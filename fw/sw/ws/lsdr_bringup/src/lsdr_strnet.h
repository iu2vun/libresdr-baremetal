/*
 * lsdr_strnet.h - streaming su UDP senza copie (passo 4.13d).
 *
 * Il buffer circolare in DDR scritto dal PL (lsdr_stream) viene spedito come flusso continuo di
 * byte, a pezzi di al massimo STRNET_CHUNK byte, un datagramma UDP per pezzo. Ogni datagramma:
 *   u32 seq        numero progressivo del datagramma (da 0)
 *   u32 first      posizione nel pezzo del primo pacchetto PL che vi inizia (0xFFFFFFFF = nessuno)
 *   u64 offset     posizione del pezzo nel flusso (byte dall'avvio)
 *   dati           byte del buffer, cosi' come sono
 * Si spediscono pezzi pieni; un pezzo corto parte solo se i dati restano fermi da STRNET_FLUSH_US
 * (flusso lento: latenza bassa senza moltiplicare i datagrammi piccoli a flusso medio).
 * Il PC rimette in fila i pezzi per offset; dopo una perdita si riaggancia con "first".
 * I dati non vengono copiati: ogni datagramma e' un frame del GEM con l'intestazione in un buffer
 * proprio e i dati presi direttamente dalla DDR (2 zone se il pezzo scavalca la fine del buffer).
 * RP del PL avanza quando il GEM ha trasmesso il frame.
 *
 * Indipendente dall'hardware: le operazioni passano dalla struttura strnet_io_t.
 */
#ifndef LSDR_STRNET_H
#define LSDR_STRNET_H

#include <stdint.h>
#include "lsdr_net.h"

#define STRNET_PORT     50001U          /* porta sorgente dei datagrammi */
#define STRNET_HDR      16U
#define STRNET_CHUNK    1456U           /* 1472 - 16, multiplo di 8 */
#define STRNET_NONE     0xFFFFFFFFU
#define STRNET_BURST    48U             /* datagrammi al massimo per chiamata di poll */
#define STRNET_FLUSH_US 2000U           /* un pezzo corto parte solo se i dati aspettano da 2 ms:
                                           il PL avanza WP a pacchetti interi (8 KB ogni ~133 us a 61 MB/s) */

typedef struct {
    uint32_t ring_addr;                 /* indirizzo fisico del buffer */
    uint32_t ring_size;                 /* potenza di 2 */
    uint32_t (*rd_wp)(void);            /* WP del PL: byte totali scritti (mod 2^32) */
    void     (*wr_rp)(uint32_t rp);     /* RP del PL: byte totali liberati */
    uint32_t (*rd32)(uint32_t pos);     /* parola a 32 bit del buffer alla posizione pos (mod 2^32) */
    uint8_t *(*tx_alloc)(uint32_t nseg);
    int      (*tx_send)(uint8_t *hdr, uint32_t hdr_len, const uint32_t *addr, const uint32_t *len,
                        uint32_t n, uint32_t cookie);   /* 0 = in coda */
    uint32_t (*now_us)(void);           /* orologio in microsecondi (mod 2^32) */
} strnet_io_t;

typedef struct {
    int      on;
    net_peer_t dst;
    uint64_t sent;          /* byte messi in coda */
    uint64_t acked;         /* byte trasmessi (RP) */
    uint32_t datagrams;
    uint32_t partial;       /* datagrammi piu' corti di STRNET_CHUNK (flusso lento) */
    uint32_t wrapped;       /* datagrammi che scavalcano la fine del buffer */
    uint32_t tx_full;       /* attese per coda di trasmissione piena */
    uint32_t sync_err;      /* intestazioni PL non valide (aggancio perso) */
    uint32_t inflight;      /* datagrammi in volo */
} strnet_stats_t;

void strnet_init(const strnet_io_t *io);
/* da chiamare subito dopo l'avvio dello streaming PL (buffer azzerato, WP = 0);
   -1 se ci sono ancora frame dello streaming precedente in coda (riprovare) */
int  strnet_start(const net_peer_t *dst);
int  strnet_busy(void);
void strnet_stop(void);
int  strnet_active(void);
void strnet_poll(void);
void strnet_tx_done(uint32_t cookie);
const strnet_stats_t *strnet_get_stats(void);

#endif
