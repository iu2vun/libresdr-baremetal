/*
 * lsdr_strnet.c - streaming su UDP senza copie (vedi lsdr_strnet.h)
 */
#include <string.h>
#include "lsdr_strnet.h"

#define PL_MAGIC    0x534CU

static strnet_io_t    g_io;
static strnet_stats_t g_st;
static uint64_t       g_next_pkt;       /* inizio del prossimo pacchetto PL nel flusso */
static int            g_sync;           /* 1 = g_next_pkt valido */
static int            g_wait;           /* 1 = dati in attesa di formare un pezzo pieno */
static uint32_t       g_wait_t0;

static void put32le(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

void strnet_init(const strnet_io_t *io)
{
    g_io = *io;
    memset(&g_st, 0, sizeof(g_st));
}

int strnet_busy(void) { return g_st.inflight != 0; }

int strnet_start(const net_peer_t *dst)
{
    if (g_st.inflight)
        return -1;                          /* frame dello streaming precedente ancora in coda */
    memset(&g_st, 0, sizeof(g_st));
    g_st.dst = *dst;
    g_next_pkt = 0;
    g_sync = 1;
    g_wait = 0;
    g_st.on = 1;
    return 0;
}

void strnet_stop(void)
{
    g_st.on = 0;
}

int strnet_active(void) { return g_st.on; }
const strnet_stats_t *strnet_get_stats(void) { return &g_st; }

/* frame trasmesso: cookie = byte totali alla fine del pezzo (mod 2^32); i frame finiscono in ordine */
void strnet_tx_done(uint32_t cookie)
{
    uint32_t d = cookie - (uint32_t)g_st.acked;
    if (g_st.inflight)
        g_st.inflight--;
    if (!g_st.on)
        return;                             /* streaming fermato: il PL non va piu' toccato */
    g_st.acked += d;
    g_io.wr_rp(cookie);
}

/* posizione nel pezzo [off, off+len) del primo pacchetto PL che vi inizia; aggiorna g_next_pkt */
static uint32_t first_packet(uint64_t off, uint32_t len)
{
    uint32_t first = STRNET_NONE, w0, plen;

    while (g_sync && g_next_pkt < off + len) {
        w0 = g_io.rd32((uint32_t)g_next_pkt);
        plen = g_io.rd32((uint32_t)g_next_pkt + 4U);
        if ((w0 & 0xFFFFU) != PL_MAGIC || plen < 32U || (plen & 7U) || plen > g_io.ring_size / 2U) {
            g_sync = 0;                     /* non dovrebbe succedere: il PC si riaggancera' da solo */
            g_st.sync_err++;
            break;
        }
        if (first == STRNET_NONE)
            first = (uint32_t)(g_next_pkt - off);
        g_next_pkt += plen;
    }
    return first;
}

void strnet_poll(void)
{
    uint32_t wp, avail, len, pos, n, k, addr[2], lens[2];
    uint8_t *h;

    if (!g_st.on)
        return;
    wp = g_io.rd_wp();
    for (k = 0; k < STRNET_BURST; k++) {
        avail = wp - (uint32_t)g_st.sent;
        if (avail == 0)
            break;
        /* pezzi pieni; un pezzo corto solo se i dati aspettano da STRNET_FLUSH_US */
        if (avail < STRNET_CHUNK) {
            uint32_t now = g_io.now_us();
            if (!g_wait) {
                g_wait = 1;
                g_wait_t0 = now;
                break;
            }
            if (now - g_wait_t0 < STRNET_FLUSH_US)
                break;
        }
        len = avail < STRNET_CHUNK ? avail : STRNET_CHUNK;
        pos = (uint32_t)g_st.sent & (g_io.ring_size - 1U);
        if (pos + len > g_io.ring_size) {
            lens[0] = g_io.ring_size - pos;
            lens[1] = len - lens[0];
            n = 2;
        } else {
            lens[0] = len;
            n = 1;
        }
        addr[0] = g_io.ring_addr + pos;
        addr[1] = g_io.ring_addr;
        h = g_io.tx_alloc(n + 1U);
        if (h == NULL) {
            g_st.tx_full++;
            break;
        }
        {
        uint64_t save_next = g_next_pkt;
        int save_sync = g_sync;
        net_udp_hdr(h, &g_st.dst, STRNET_PORT, (uint16_t)(STRNET_HDR + len));
        put32le(h + NET_UDP_HDR_LEN + 0, g_st.datagrams);
        put32le(h + NET_UDP_HDR_LEN + 4, first_packet(g_st.sent, len));
        put32le(h + NET_UDP_HDR_LEN + 8, (uint32_t)g_st.sent);
        put32le(h + NET_UDP_HDR_LEN + 12, (uint32_t)(g_st.sent >> 32));
        if (g_io.tx_send(h, NET_UDP_HDR_LEN + STRNET_HDR, addr, lens, n, (uint32_t)(g_st.sent + len)) != 0) {
            g_next_pkt = save_next;             /* il pezzo verra' ripreso uguale al prossimo giro */
            g_sync = save_sync;
            g_st.tx_full++;
            break;
        }
        }
        g_wait = 0;
        g_st.sent += len;
        g_st.datagrams++;
        g_st.inflight++;
        if (len < STRNET_CHUNK) g_st.partial++;
        if (n == 2) g_st.wrapped++;
    }
}
