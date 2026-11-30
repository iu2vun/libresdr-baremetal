/*
 * lsdr_net.h - stack minimo: Ethernet II, ARP, IPv4 (senza frammentazione), ICMP echo, UDP.
 *
 * Non dipende dall'hardware: trasmette con le due funzioni passate a net_init
 * (alloc di un buffer e invio) e riceve da net_input(). Tutto a polling, un solo thread.
 * Indirizzi IP in ordine host (0xC0A83202 = 192.168.50.2).
 */
#ifndef LSDR_NET_H
#define LSDR_NET_H

#include <stdint.h>

#define NET_UDP_ECHO_PORT   7U      /* servizio di eco UDP per le prove */
#define NET_ARP_N           4U
#define NET_UDP_MAX         1472U   /* carico UDP massimo senza frammentazione */

typedef uint8_t *(*net_tx_alloc_fn)(void);
typedef int (*net_tx_send_fn)(uint8_t *buf, uint32_t len);

typedef struct {
    uint32_t ip;
    uint8_t  mac[6];
    uint16_t port;
} net_peer_t;

/* callback UDP: src = mittente (IP, MAC, porta), dport = porta locale */
typedef void (*net_udp_cb)(const net_peer_t *src, uint16_t dport, const uint8_t *data, uint16_t len);

typedef struct {
    uint32_t rx_frames, rx_not_ours, rx_bad;      /* frame visti, non per noi, malformati */
    uint32_t rx_arp_req, rx_arp_rep, tx_arp;
    uint32_t rx_ip, rx_ip_csum, rx_ip_frag, rx_ip_other;
    uint32_t rx_icmp_echo, tx_icmp_echo, rx_icmp_other;
    uint32_t rx_udp, rx_udp_csum, rx_udp_noport, tx_udp;
    uint32_t tx_noroute, tx_full;
} net_stats_t;

typedef struct {
    uint32_t ip;
    uint8_t  mac[6];
    uint32_t age;             /* 0 = libero; piu' alto = piu' recente */
} net_arp_entry_t;

void net_init(const uint8_t mac[6], uint32_t ip, uint32_t mask, net_tx_alloc_fn alloc, net_tx_send_fn send);
void net_input(const uint8_t *frame, uint32_t len);
void net_announce(void);                         /* ARP gratuito (al link up) */
int  net_udp_bind(uint16_t port, net_udp_cb cb); /* 0 ok, -1 tabella piena */
/* invio a un peer con IP e MAC noti (di solito quelli ricevuti nel callback);
   restituisce 0 se messo in coda */
int  net_udp_send(const net_peer_t *dst, uint16_t sport, const void *data, uint16_t len);
/* intestazioni Ethernet + IPv4 + UDP (42 byte, checksum UDP 0) per un carico di len byte che il
   chiamante trasmette per conto suo (streaming senza copie); restituisce la lunghezza */
uint32_t net_udp_hdr(uint8_t *f, const net_peer_t *dst, uint16_t sport, uint16_t len);
#define NET_UDP_HDR_LEN 42U
int  net_arp_lookup(uint32_t ip, uint8_t mac[6]);

uint32_t net_ip(void);
uint32_t net_mask(void);
const net_stats_t *net_get_stats(void);
void net_clear_stats(void);
const net_arp_entry_t *net_arp_table(void);

uint16_t net_csum(const void *data, uint32_t len, uint32_t init);

#endif
