/*
 * lsdr_eth.h - GEM0 del PS + PHY RTL8211E, senza lwIP e senza interrupt.
 *
 * Descrittori e buffer in 1 MB di DDR non in cache (LSDR_ETH_MEM_ADDR), subito sotto
 * il buffer dello streaming. Il servizio gira a polling: lsdr_eth_poll() riceve i
 * frame, li passa al callback registrato, recupera i descrittori trasmessi e ogni
 * 500 ms controlla il link (velocita' e duplex dal PHY, clock TX nello SLCR).
 */
#ifndef LSDR_ETH_H
#define LSDR_ETH_H

#include "xil_types.h"

#define LSDR_ETH_MEM_ADDR   0x3DF00000U   /* 1 MB non in cache */
#define LSDR_ETH_RX_N       32U
#define LSDR_ETH_TX_N       256U
#define LSDR_ETH_MAX_SEG    4U            /* descrittori per frame */
#define LSDR_ETH_BUF_SIZE   1536U         /* frame massimo senza FCS: 1514 */

typedef void (*lsdr_eth_rx_cb)(const u8 *frame, u32 len);
typedef void (*lsdr_eth_link_cb)(int up);
typedef void (*lsdr_eth_tx_done_cb)(u32 cookie);   /* frame trasmesso (in ordine) */

typedef struct {
    int  up;              /* link attivo */
    int  speed;           /* 10, 100, 1000 (0 = non risolto) */
    int  fdx;             /* full duplex */
    u32  phy_addr;
    u32  phy_id;
    u32  link_changes;
} lsdr_eth_link_t;

typedef struct {
    /* contatori software */
    u32 rx_frames;        /* frame consegnati allo stack */
    u32 rx_bad_desc;      /* frame su piu' buffer o senza SOF/EOF (scartati) */
    u32 rx_bna;           /* "buffer not available": descrittori RX esauriti */
    u32 rx_ovr;           /* overrun RX */
    u32 tx_frames;        /* frame messi in coda */
    u32 tx_full;          /* invii rifiutati per coda piena */
    u32 tx_err;           /* errori di trasmissione (retry, underrun, esaurimento) */
    /* contatori hardware del GEM (accumulati: i registri si azzerano alla lettura) */
    u32 hw_tx_ok;
    u32 hw_rx_ok;
    u32 hw_rx_fcs;
    u32 hw_rx_sym;
    u32 hw_rx_align;
    u32 hw_rx_res;
    u32 hw_rx_ovr;
    u32 hw_rx_len;
    u32 hw_rx_under;
    u32 hw_rx_over;
    u32 hw_tx_urun;
} lsdr_eth_stats_t;

int  lsdr_eth_init(const u8 mac[6]);
int  lsdr_eth_ready(void);
void lsdr_eth_set_rx_cb(lsdr_eth_rx_cb cb);
void lsdr_eth_set_link_cb(lsdr_eth_link_cb cb);
void lsdr_eth_poll(void);

/* trasmissione: alloc restituisce un buffer da riempire (NULL se la coda e' piena),
   send lo mette in coda con la lunghezza indicata (completata a 60 byte se piu' corta) */
u8  *lsdr_eth_tx_alloc(void);
int  lsdr_eth_tx_send(u8 *buf, u32 len);

/* frame su piu' descrittori senza copie: un'intestazione nel buffer restituito da sg_alloc
   (nseg = descrittori totali, intestazione compresa) seguita da n zone di memoria qualsiasi
   (DDR non in cache). cb(cookie) viene chiamato quando il frame e' stato trasmesso. */
u8  *lsdr_eth_tx_sg_alloc(u32 nseg);
int  lsdr_eth_tx_sg_send(u8 *hdr, u32 hdr_len, const u32 *addr, const u32 *len, u32 n,
                         lsdr_eth_tx_done_cb cb, u32 cookie);
u32  lsdr_eth_tx_inflight(void);     /* descrittori in coda */

void lsdr_eth_get_link(lsdr_eth_link_t *l);
void lsdr_eth_get_stats(lsdr_eth_stats_t *s);
void lsdr_eth_clear_stats(void);
void lsdr_eth_get_mac(u8 mac[6]);

/* PHY */
int  lsdr_eth_phy_read(u32 reg, u16 *val);
int  lsdr_eth_phy_write(u32 reg, u16 val);
void lsdr_eth_restart_an(void);
/* ritardi RGMII del RTL8211E (pagina estesa 0xA4, registro 0x1C):
   bit 13 = forza i ritardi dai bit 12/11 invece che dai pin di strap */
int  lsdr_eth_rgmii_get(u16 *reg1c);
int  lsdr_eth_rgmii_set(u16 bits13_11);

#endif
