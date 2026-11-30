/*
 * lsdr_net.c - stack minimo ARP / IPv4 / ICMP echo / UDP (vedi lsdr_net.h)
 */
#include <string.h>
#include "lsdr_net.h"

#define ETH_HLEN    14U
#define IP_HLEN     20U
#define UDP_HLEN    8U
#define ET_IP       0x0800U
#define ET_ARP      0x0806U
#define IPP_ICMP    1U
#define IPP_UDP     17U
#define NET_UDP_N   8U

static uint8_t  g_mac[6];
static uint32_t g_ip, g_mask;
static uint16_t g_ip_id;
static uint32_t g_arp_clock;
static net_tx_alloc_fn g_alloc;
static net_tx_send_fn  g_send;
static net_stats_t     g_st;
static net_arp_entry_t g_arp[NET_ARP_N];
static struct { uint16_t port; net_udp_cb cb; } g_udp[NET_UDP_N];

static const uint8_t bcast_mac[6] = { 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF };

/* ------------------------------------------------------------------------ */
/* utilita'                                                                  */
/* ------------------------------------------------------------------------ */

static uint16_t get16(const uint8_t *p) { return (uint16_t)((p[0] << 8) | p[1]); }
static uint32_t get32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}
static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v;
}

/* somma in complemento a uno (RFC 1071); init = somma parziale precedente */
uint16_t net_csum(const void *data, uint32_t len, uint32_t init)
{
    const uint8_t *p = (const uint8_t *)data;
    uint32_t s = init;
    while (len > 1U) {
        s += ((uint32_t)p[0] << 8) | p[1];
        p += 2;
        len -= 2U;
    }
    if (len)
        s += (uint32_t)p[0] << 8;
    while (s >> 16)
        s = (s & 0xFFFFU) + (s >> 16);
    return (uint16_t)~s;
}

static uint32_t pseudo_sum(uint32_t src, uint32_t dst, uint8_t proto, uint16_t len)
{
    return (src >> 16) + (src & 0xFFFFU) + (dst >> 16) + (dst & 0xFFFFU) + proto + len;
}

static void eth_hdr(uint8_t *f, const uint8_t *dst, uint16_t type)
{
    memcpy(f, dst, 6);
    memcpy(f + 6, g_mac, 6);
    put16(f + 12, type);
}

static void ip_hdr(uint8_t *ip, uint32_t dst, uint8_t proto, uint16_t payload)
{
    ip[0] = 0x45;
    ip[1] = 0;
    put16(ip + 2, (uint16_t)(IP_HLEN + payload));
    put16(ip + 4, g_ip_id++);
    put16(ip + 6, 0x4000U);          /* DF */
    ip[8] = 64;
    ip[9] = proto;
    put16(ip + 10, 0);
    put32(ip + 12, g_ip);
    put32(ip + 16, dst);
    put16(ip + 10, net_csum(ip, IP_HLEN, 0));
}

static uint8_t *tx_alloc(void)
{
    uint8_t *b = g_alloc != NULL ? g_alloc() : NULL;
    if (b == NULL)
        g_st.tx_full++;
    return b;
}

/* ------------------------------------------------------------------------ */
/* ARP                                                                       */
/* ------------------------------------------------------------------------ */

static void arp_learn(uint32_t ip, const uint8_t *mac)
{
    uint32_t i, k = 0;
    if (ip == 0 || (mac[0] & 1U))
        return;
    for (i = 0; i < NET_ARP_N; i++) {
        if (g_arp[i].age && g_arp[i].ip == ip) { k = i; goto set; }
    }
    for (i = 1; i < NET_ARP_N; i++)          /* libero o meno recente */
        if (g_arp[i].age < g_arp[k].age)
            k = i;
set:
    g_arp[k].ip = ip;
    memcpy(g_arp[k].mac, mac, 6);
    g_arp[k].age = ++g_arp_clock;
}

int net_arp_lookup(uint32_t ip, uint8_t mac[6])
{
    uint32_t i;
    for (i = 0; i < NET_ARP_N; i++) {
        if (g_arp[i].age && g_arp[i].ip == ip) {
            memcpy(mac, g_arp[i].mac, 6);
            return 0;
        }
    }
    return -1;
}

static void arp_send(uint16_t op, const uint8_t *eth_dst, const uint8_t *tha, uint32_t tpa)
{
    uint8_t *f = tx_alloc(), *a;
    if (f == NULL)
        return;
    eth_hdr(f, eth_dst, ET_ARP);
    a = f + ETH_HLEN;
    put16(a + 0, 1);         /* Ethernet */
    put16(a + 2, ET_IP);
    a[4] = 6;
    a[5] = 4;
    put16(a + 6, op);
    memcpy(a + 8, g_mac, 6);
    put32(a + 14, g_ip);
    memcpy(a + 18, tha, 6);
    put32(a + 24, tpa);
    g_send(f, ETH_HLEN + 28U);
    g_st.tx_arp++;
}

void net_announce(void)
{
    static const uint8_t zero[6] = { 0 };
    arp_send(1, bcast_mac, zero, g_ip);      /* richiesta gratuita: sender = target = noi */
}

static void arp_input(const uint8_t *a, uint32_t len)
{
    uint16_t op;
    uint32_t spa, tpa;

    if (len < 28U || get16(a) != 1U || get16(a + 2) != ET_IP || a[4] != 6 || a[5] != 4) {
        g_st.rx_bad++;
        return;
    }
    op = get16(a + 6);
    spa = get32(a + 14);
    tpa = get32(a + 24);
    if (tpa != g_ip) {
        g_st.rx_not_ours++;
        return;
    }
    arp_learn(spa, a + 8);
    if (op == 1U) {
        g_st.rx_arp_req++;
        arp_send(2, a + 8, a + 8, spa);
    } else if (op == 2U) {
        g_st.rx_arp_rep++;
    }
}

/* ------------------------------------------------------------------------ */
/* ICMP                                                                      */
/* ------------------------------------------------------------------------ */

static void icmp_input(const uint8_t *eth_src, uint32_t src, const uint8_t *m, uint16_t len)
{
    uint8_t *f;

    if (len < 8U || net_csum(m, len, 0) != 0) {
        g_st.rx_bad++;
        return;
    }
    if (m[0] != 8U) {                        /* solo echo request */
        g_st.rx_icmp_other++;
        return;
    }
    g_st.rx_icmp_echo++;
    f = tx_alloc();
    if (f == NULL)
        return;
    eth_hdr(f, eth_src, ET_IP);
    ip_hdr(f + ETH_HLEN, src, IPP_ICMP, len);
    memcpy(f + ETH_HLEN + IP_HLEN, m, len);
    f[ETH_HLEN + IP_HLEN] = 0;               /* echo reply */
    f[ETH_HLEN + IP_HLEN + 1] = 0;
    put16(f + ETH_HLEN + IP_HLEN + 2, 0);
    put16(f + ETH_HLEN + IP_HLEN + 2, net_csum(f + ETH_HLEN + IP_HLEN, len, 0));
    g_send(f, ETH_HLEN + IP_HLEN + len);
    g_st.tx_icmp_echo++;
}

/* ------------------------------------------------------------------------ */
/* UDP                                                                       */
/* ------------------------------------------------------------------------ */

int net_udp_bind(uint16_t port, net_udp_cb cb)
{
    uint32_t i;
    for (i = 0; i < NET_UDP_N; i++) {
        if (g_udp[i].cb == NULL || g_udp[i].port == port) {
            g_udp[i].port = port;
            g_udp[i].cb = cb;
            return 0;
        }
    }
    return -1;
}

int net_udp_send(const net_peer_t *dst, uint16_t sport, const void *data, uint16_t len)
{
    uint8_t *f, *u;
    uint16_t c;

    if (len > NET_UDP_MAX)
        return -1;
    f = tx_alloc();
    if (f == NULL)
        return -1;
    eth_hdr(f, dst->mac, ET_IP);
    ip_hdr(f + ETH_HLEN, dst->ip, IPP_UDP, (uint16_t)(UDP_HLEN + len));
    u = f + ETH_HLEN + IP_HLEN;
    put16(u + 0, sport);
    put16(u + 2, dst->port);
    put16(u + 4, (uint16_t)(UDP_HLEN + len));
    put16(u + 6, 0);
    memcpy(u + UDP_HLEN, data, len);
    c = net_csum(u, UDP_HLEN + len, pseudo_sum(g_ip, dst->ip, IPP_UDP, (uint16_t)(UDP_HLEN + len)));
    put16(u + 6, c ? c : 0xFFFFU);
    g_send(f, ETH_HLEN + IP_HLEN + UDP_HLEN + len);
    g_st.tx_udp++;
    return 0;
}

uint32_t net_udp_hdr(uint8_t *f, const net_peer_t *dst, uint16_t sport, uint16_t len)
{
    uint8_t *u = f + ETH_HLEN + IP_HLEN;
    eth_hdr(f, dst->mac, ET_IP);
    ip_hdr(f + ETH_HLEN, dst->ip, IPP_UDP, (uint16_t)(UDP_HLEN + len));
    put16(u + 0, sport);
    put16(u + 2, dst->port);
    put16(u + 4, (uint16_t)(UDP_HLEN + len));
    put16(u + 6, 0);                 /* checksum UDP assente (ammesso in IPv4) */
    g_st.tx_udp++;
    return ETH_HLEN + IP_HLEN + UDP_HLEN;
}

static void udp_echo(const net_peer_t *src, uint16_t dport, const uint8_t *data, uint16_t len)
{
    net_udp_send(src, dport, data, len);
}

static void udp_input(const uint8_t *eth_src, uint32_t src, uint32_t dst, const uint8_t *u, uint16_t len)
{
    uint16_t ulen, dport;
    uint32_t i;
    net_peer_t peer;

    if (len < UDP_HLEN || (ulen = get16(u + 4)) < UDP_HLEN || ulen > len) {
        g_st.rx_bad++;
        return;
    }
    if (get16(u + 6) != 0 && net_csum(u, ulen, pseudo_sum(src, dst, IPP_UDP, ulen)) != 0) {
        g_st.rx_udp_csum++;
        return;
    }
    g_st.rx_udp++;
    dport = get16(u + 2);
    for (i = 0; i < NET_UDP_N; i++) {
        if (g_udp[i].cb != NULL && g_udp[i].port == dport) {
            peer.ip = src;
            memcpy(peer.mac, eth_src, 6);
            peer.port = get16(u);
            g_udp[i].cb(&peer, dport, u + UDP_HLEN, (uint16_t)(ulen - UDP_HLEN));
            return;
        }
    }
    g_st.rx_udp_noport++;
}

/* ------------------------------------------------------------------------ */
/* IPv4 e ingresso                                                           */
/* ------------------------------------------------------------------------ */

static void ip_input(const uint8_t *eth_src, const uint8_t *ip, uint32_t len)
{
    uint32_t ihl, tot, src, dst, bc;

    if (len < IP_HLEN || (ip[0] >> 4) != 4U) {
        g_st.rx_bad++;
        return;
    }
    ihl = (ip[0] & 0x0FU) * 4U;
    tot = get16(ip + 2);
    if (ihl < IP_HLEN || tot < ihl || tot > len) {
        g_st.rx_bad++;
        return;
    }
    dst = get32(ip + 16);
    bc = g_ip | ~g_mask;
    if (dst != g_ip && dst != bc && dst != 0xFFFFFFFFU) {
        g_st.rx_not_ours++;
        return;
    }
    if (net_csum(ip, ihl, 0) != 0) {
        g_st.rx_ip_csum++;
        return;
    }
    if (get16(ip + 6) & 0x3FFFU) {           /* MF o offset != 0 */
        g_st.rx_ip_frag++;
        return;
    }
    g_st.rx_ip++;
    src = get32(ip + 12);
    if (dst == g_ip && (src & g_mask) == (g_ip & g_mask))
        arp_learn(src, eth_src);
    switch (ip[9]) {
    case IPP_ICMP:
        if (dst == g_ip)
            icmp_input(eth_src, src, ip + ihl, (uint16_t)(tot - ihl));
        break;
    case IPP_UDP:
        udp_input(eth_src, src, dst, ip + ihl, (uint16_t)(tot - ihl));
        break;
    default:
        g_st.rx_ip_other++;
        break;
    }
}

void net_input(const uint8_t *f, uint32_t len)
{
    uint16_t type;

    g_st.rx_frames++;
    if (len < ETH_HLEN) {
        g_st.rx_bad++;
        return;
    }
    if (memcmp(f, g_mac, 6) != 0 && memcmp(f, bcast_mac, 6) != 0) {
        g_st.rx_not_ours++;
        return;
    }
    type = get16(f + 12);
    if (type == ET_ARP)
        arp_input(f + ETH_HLEN, len - ETH_HLEN);
    else if (type == ET_IP)
        ip_input(f + 6, f + ETH_HLEN, len - ETH_HLEN);
    else
        g_st.rx_not_ours++;
}

/* ------------------------------------------------------------------------ */

void net_init(const uint8_t mac[6], uint32_t ip, uint32_t mask, net_tx_alloc_fn alloc, net_tx_send_fn send)
{
    memcpy(g_mac, mac, 6);
    g_ip = ip;
    g_mask = mask;
    g_alloc = alloc;
    g_send = send;
    g_ip_id = 1;
    memset(&g_st, 0, sizeof(g_st));
    memset(g_arp, 0, sizeof(g_arp));
    memset(g_udp, 0, sizeof(g_udp));
    net_udp_bind(NET_UDP_ECHO_PORT, udp_echo);
}

uint32_t net_ip(void) { return g_ip; }
uint32_t net_mask(void) { return g_mask; }
const net_stats_t *net_get_stats(void) { return &g_st; }
void net_clear_stats(void) { memset(&g_st, 0, sizeof(g_st)); }
const net_arp_entry_t *net_arp_table(void) { return g_arp; }
