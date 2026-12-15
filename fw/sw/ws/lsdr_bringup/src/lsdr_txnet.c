/*
 * lsdr_txnet.c - vedi lsdr_txnet.h
 */
#include <string.h>
#include "xil_cache.h"
#include "lsdr_regs.h"
#include "lsdr_net.h"
#include "lsdr_txnet.h"

static txnet_stats_t g_st;
static uint32_t g_expect_seq;
static int      g_have_seq;

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void put(uint32_t dst, const uint8_t *src, uint32_t n)
{
    memcpy((void *)(uintptr_t)dst, src, n);
    Xil_DCacheFlushRange((UINTPTR)dst, n);          /* il PL legge dalla DDR: i dati devono esserci davvero */
}

static void txnet_input(const net_peer_t *src, uint16_t dport, const uint8_t *d, uint16_t len)
{
    uint32_t seq, off, n, type;
    (void)src; (void)dport;
    if (len < TXNET_HDR || (d[0] | (d[1] << 8)) != TXNET_MAGIC) {
        g_st.bad++;
        return;
    }
    type = d[2];
    seq  = rd32(d + 4);
    off  = rd32(d + 8);
    n    = (uint32_t)len - TXNET_HDR;
    d   += TXNET_HDR;
    if (g_have_seq && seq != g_expect_seq)
        g_st.gaps++;
    g_have_seq = 1;
    g_expect_seq = seq + 1U;
    g_st.last_seq = seq;

    switch (type) {
    case TXNET_T_WRITE:
        if (n == 0U || (n & 3U) || (off & 3U) || off > LSDR_TXBUF_SIZE || n > LSDR_TXBUF_SIZE - off) {
            g_st.bad++;
            return;
        }
        put(LSDR_TXBUF_ADDR + off, d, n);
        break;
    case TXNET_T_STREAM: {
        uint32_t base = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_BASE);
        uint32_t size = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_LEN);
        uint32_t prod = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_PROD);
        uint32_t cons = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_CONS);
        uint32_t pos, first;           /* LEN potenza di 2: la posizione resta coerente quando 'queued' scavalca 2^32 */
        if (n == 0U || (n & 7U) || size < 128U || (size & (size - 1U)) || base < LSDR_TXBUF_ADDR || base - LSDR_TXBUF_ADDR > LSDR_TXBUF_SIZE ||
            size > LSDR_TXBUF_SIZE - (base - LSDR_TXBUF_ADDR)) {
            g_st.bad++;
            return;
        }
        if ((prod - cons) + n > size) {              /* niente spazio: la sorgente DDR non ha ancora letto */
            g_st.overflow++;
            return;
        }
        pos = g_st.queued % size;
        first = size - pos;
        if (n <= first) {
            put(base + pos, d, n);
        } else {
            put(base + pos, d, first);
            put(base, d + first, n - first);
        }
        g_st.queued += n;
        lsdr_wr(LSDR_TX_BASE + TXD_REG_DMA_PROD, prod + n);
        break;
    }
    case TXNET_T_RESET:
        g_st.queued = 0U;
        lsdr_wr(LSDR_TX_BASE + TXD_REG_DMA_PROD, 0U);
        g_have_seq = 0;
        return;
    default:
        g_st.bad++;
        return;
    }
    g_st.pkts++;
    g_st.bytes += n;
}

void txnet_start(void)
{
    memset(&g_st, 0, sizeof g_st);
    g_have_seq = 0;
    net_udp_bind(TXNET_PORT, txnet_input);
}

const txnet_stats_t *txnet_get_stats(void) { return &g_st; }

void txnet_status(uint32_t w[TXNET_STATUS_WORDS])
{
    w[0]  = g_st.pkts;
    w[1]  = g_st.bytes;
    w[2]  = g_st.bad;
    w[3]  = g_st.gaps;
    w[4]  = g_st.overflow;
    w[5]  = g_st.last_seq;
    w[6]  = g_st.queued;
    w[7]  = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_PROD);
    w[8]  = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_CONS);
    w[9]  = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_STATUS);
    w[10] = lsdr_rd(LSDR_TX_BASE + TXD_REG_DMA_CTRL);
    w[11] = lsdr_rd(LSDR_TX_BASE + TXD_REG_STATUS);
}
