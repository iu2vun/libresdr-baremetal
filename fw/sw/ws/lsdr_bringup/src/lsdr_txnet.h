/*
 * lsdr_txnet.h - dati TX dal PC su UDP 50002 verso il buffer in DDR letto dal PL (passi 5b e 5c).
 *
 * Datagramma (little endian), intestazione di 16 byte seguita dai dati:
 *   u16 magic 0x5854 ("TX")   u8 tipo   u8 flag   u32 seq   u32 offset   u32 riservato
 *   tipo 1 SCRIVI : copia i dati nel buffer TX all'offset indicato (caricamento di una forma d'onda, passo 5b)
 *   tipo 2 FLUSSO : accoda i dati al buffer circolare (BASE/LEN dai registri DMA del PL) e fa avanzare PROD
 *                   (passo 5c); i dati che non ci stanno vengono scartati e contati (overflow)
 *   tipo 3 AZZERA : azzera i puntatori del flusso (PROD = 0, byte accodati = 0); da dare con la lettura DDR ferma
 *   Non c'e' risposta: il PC controlla lo stato con il comando LSDR_CMD_TX_STATUS (UDP 50000).
 * Il buffer TX sta in DDR da LSDR_TXBUF_ADDR per LSDR_TXBUF_SIZE byte (256 MB), fuori dal firmware e dall'anello RX.
 */
#ifndef LSDR_TXNET_H
#define LSDR_TXNET_H

#include <stdint.h>

#define TXNET_PORT          50002U
#define TXNET_MAGIC         0x5854U
#define TXNET_HDR           16U
#define TXNET_T_WRITE       1U
#define TXNET_T_STREAM      2U
#define TXNET_T_RESET       3U
#define LSDR_TXBUF_ADDR     0x2C000000U
#define LSDR_TXBUF_SIZE     0x10000000U

#define TXNET_STATUS_WORDS  12U

typedef struct {
    uint32_t pkts;          /* datagrammi validi */
    uint32_t bytes;         /* byte copiati */
    uint32_t bad;           /* intestazione errata, fuori dal buffer, lunghezza non valida */
    uint32_t gaps;          /* salti nel numero di sequenza (datagrammi persi o fuori ordine) */
    uint32_t overflow;      /* datagrammi di flusso scartati per mancanza di spazio */
    uint32_t last_seq;
    uint32_t queued;        /* byte di flusso accodati in totale (mod 2^32) */
} txnet_stats_t;

void txnet_start(void);
const txnet_stats_t *txnet_get_stats(void);
/* riempie TXNET_STATUS_WORDS parole: pkts, bytes, bad, gaps, overflow, last_seq, queued, PROD, CONS, DMA_STATUS,
   DMA_CTRL, TX_STATUS */
void txnet_status(uint32_t w[TXNET_STATUS_WORDS]);

#endif
