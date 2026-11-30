/*
 * lsdr_eth.c - GEM0 del PS + PHY RTL8211E a polling (vedi lsdr_eth.h)
 */
#include <string.h>
#include "lsdr_eth.h"
#include "board_ps.h"
#include "xparameters.h"
#include "xil_io.h"
#include "xil_mmu.h"
#include "xil_cache.h"
#include "xpseudo_asm.h"
#include "xemacps_hw.h"
#include "xtime_l.h"
#include "xstatus.h"
#include "sleep.h"

#define GEM_BASE        XPAR_XEMACPS_0_BASEADDR

#define SLCR_LOCK       0xF8000004U
#define SLCR_UNLOCK     0xF8000008U
#define SLCR_GEM0_CLK   0xF8000140U
#define SLCR_LOCK_KEY   0x767BU
#define SLCR_UNLOCK_KEY 0xDF0DU

#define PHY_BMCR        0x00U
#define PHY_BMSR        0x01U
#define PHY_PHYSR       0x11U     /* RTL8211E: PHY specific status */
#define PHY_PAGESEL     0x1FU
#define PHY_EXTPAGE     0x1EU

#define LINK_CHECK_MS   500U

/* descrittore del GEM: parola 0 indirizzo + flag, parola 1 stato/controllo */
typedef struct {
    volatile u32 addr;
    volatile u32 ctrl;
} gem_bd_t;

/* disposizione della zona non in cache */
#define MEM_RXBD   (LSDR_ETH_MEM_ADDR + 0x00000U)
#define MEM_TXBD   (LSDR_ETH_MEM_ADDR + 0x00400U)
#define MEM_RXBUF  (LSDR_ETH_MEM_ADDR + 0x01000U)
#define MEM_TXBUF  (LSDR_ETH_MEM_ADDR + 0x10000U)

static gem_bd_t *const rxbd = (gem_bd_t *)MEM_RXBD;
static gem_bd_t *const txbd = (gem_bd_t *)MEM_TXBD;

static int g_ready;
static u8  g_mac[6];
static u32 g_rx_idx;               /* prossimo descrittore RX da controllare */
static u32 g_tx_head, g_tx_tail;   /* coda TX: [tail, head) in volo */
static lsdr_eth_rx_cb   g_rx_cb;
static lsdr_eth_link_cb g_link_cb;
static lsdr_eth_link_t  g_link;
static lsdr_eth_stats_t g_st;
static XTime g_t_link;
static u32 g_div0_1g, g_div1_1g;    /* divisori del clock TX a 1000 Mb/s */

static inline u32 gem_rd(u32 off)         { return Xil_In32(GEM_BASE + off); }
static inline void gem_wr(u32 off, u32 v) { Xil_Out32(GEM_BASE + off, v); }

static u8 *rxbuf(u32 i) { return (u8 *)(MEM_RXBUF + i * LSDR_ETH_BUF_SIZE); }
static u8 *txbuf(u32 i) { return (u8 *)(MEM_TXBUF + i * LSDR_ETH_BUF_SIZE); }

/* ------------------------------------------------------------------------ */
/* PHY                                                                       */
/* ------------------------------------------------------------------------ */

int lsdr_eth_phy_read(u32 reg, u16 *val)
{
    return mdio_read(g_link.phy_addr, reg, val);
}

int lsdr_eth_phy_write(u32 reg, u16 val)
{
    return mdio_write(g_link.phy_addr, reg, val);
}

void lsdr_eth_restart_an(void)
{
    u16 v = 0;
    lsdr_eth_phy_read(PHY_BMCR, &v);
    lsdr_eth_phy_write(PHY_BMCR, (u16)(v | 0x1200U));   /* AN enable + restart */
}

/* pagina estesa 0xA4 (pagina 7), registro 0x1C */
static int rgmii_access(u16 *rd, const u16 *wr)
{
    int r;
    u16 v = 0;
    r  = lsdr_eth_phy_write(PHY_PAGESEL, 7U);
    r |= lsdr_eth_phy_write(PHY_EXTPAGE, 0xA4U);
    r |= lsdr_eth_phy_read(0x1CU, &v);
    if (wr != NULL) {
        v = (u16)((v & ~0x3800U) | (*wr & 0x3800U));
        r |= lsdr_eth_phy_write(0x1CU, v);
        r |= lsdr_eth_phy_read(0x1CU, &v);
    }
    r |= lsdr_eth_phy_write(PHY_PAGESEL, 0U);
    if (rd != NULL)
        *rd = v;
    return r ? XST_FAILURE : XST_SUCCESS;
}

int lsdr_eth_rgmii_get(u16 *reg1c)  { return rgmii_access(reg1c, NULL); }

int lsdr_eth_rgmii_set(u16 bits13_11)
{
    int r = rgmii_access(NULL, &bits13_11);
    lsdr_eth_restart_an();
    return r;
}

/* ------------------------------------------------------------------------ */
/* Clock TX e configurazione per la velocita' del link                       */
/* ------------------------------------------------------------------------ */

static void clk_divisors(int speed, u32 *d0, u32 *d1)
{
#if defined(XPAR_XEMACPS_0_ENET_SLCR_1000Mbps_DIV0) && defined(XPAR_XEMACPS_0_ENET_SLCR_100Mbps_DIV0)
    (void)g_div0_1g; (void)g_div1_1g;
    if (speed == 1000)     { *d0 = XPAR_XEMACPS_0_ENET_SLCR_1000Mbps_DIV0; *d1 = XPAR_XEMACPS_0_ENET_SLCR_1000Mbps_DIV1; }
    else if (speed == 100) { *d0 = XPAR_XEMACPS_0_ENET_SLCR_100Mbps_DIV0;  *d1 = XPAR_XEMACPS_0_ENET_SLCR_100Mbps_DIV1; }
    else                   { *d0 = XPAR_XEMACPS_0_ENET_SLCR_10Mbps_DIV0;   *d1 = XPAR_XEMACPS_0_ENET_SLCR_10Mbps_DIV1; }
#else
    /* senza i valori del BSP: si parte da quelli che ps7_init ha impostato per 1 Gb/s */
    *d0 = g_div0_1g;
    *d1 = g_div1_1g;
    if (speed == 100) {
        *d1 *= 5U;
    } else if (speed == 10) {
        if (*d1 * 50U <= 63U) *d1 *= 50U;
        else { *d0 *= 5U; *d1 *= 10U; }
    }
#endif
}

static void apply_speed(int speed, int fdx)
{
    u32 d0, d1, v;

    clk_divisors(speed, &d0, &d1);
    Xil_Out32(SLCR_UNLOCK, SLCR_UNLOCK_KEY);
    v = Xil_In32(SLCR_GEM0_CLK);
    v = (v & ~((0x3FU << 20) | (0x3FU << 8))) | ((d1 & 0x3FU) << 20) | ((d0 & 0x3FU) << 8);
    Xil_Out32(SLCR_GEM0_CLK, v);
    Xil_Out32(SLCR_LOCK, SLCR_LOCK_KEY);

    v = gem_rd(XEMACPS_NWCFG_OFFSET) & ~(XEMACPS_NWCFG_1000_MASK | XEMACPS_NWCFG_100_MASK | XEMACPS_NWCFG_FDEN_MASK);
    if (speed == 1000) v |= XEMACPS_NWCFG_1000_MASK;
    else if (speed == 100) v |= XEMACPS_NWCFG_100_MASK;
    if (fdx) v |= XEMACPS_NWCFG_FDEN_MASK;
    gem_wr(XEMACPS_NWCFG_OFFSET, v);
}

static void link_check(void)
{
    u16 bmsr = 0, sr = 0;
    int up, speed = 0, fdx = 0;

    lsdr_eth_phy_read(PHY_BMSR, &bmsr);
    lsdr_eth_phy_read(PHY_BMSR, &bmsr);         /* bit di link latched: seconda lettura */
    lsdr_eth_phy_read(PHY_PHYSR, &sr);
    up = (bmsr & 0x0004U) && (sr & 0x0800U);     /* link + velocita'/duplex risolti */
    if (up) {
        switch ((sr >> 14) & 3U) {
        case 2:  speed = 1000; break;
        case 1:  speed = 100;  break;
        default: speed = 10;   break;
        }
        fdx = (sr & 0x2000U) ? 1 : 0;
    }
    if (up == g_link.up && (!up || (speed == g_link.speed && fdx == g_link.fdx)))
        return;
    if (up)
        apply_speed(speed, fdx);
    g_link.up = up;
    g_link.speed = speed;
    g_link.fdx = fdx;
    g_link.link_changes++;
    if (g_link_cb != NULL)
        g_link_cb(up);
}

/* ------------------------------------------------------------------------ */
/* Inizializzazione                                                          */
/* ------------------------------------------------------------------------ */

static void hw_stats_accumulate(void)
{
    g_st.hw_tx_ok    += gem_rd(XEMACPS_TXCNT_OFFSET);
    g_st.hw_tx_urun  += gem_rd(XEMACPS_TXURUNCNT_OFFSET);
    g_st.hw_rx_ok    += gem_rd(XEMACPS_RXCNT_OFFSET);
    g_st.hw_rx_under += gem_rd(XEMACPS_RXUNDRCNT_OFFSET);
    g_st.hw_rx_over  += gem_rd(XEMACPS_RXOVRCNT_OFFSET);
    g_st.hw_rx_fcs   += gem_rd(XEMACPS_RXFCSCNT_OFFSET);
    g_st.hw_rx_len   += gem_rd(XEMACPS_RXLENGTHCNT_OFFSET);
    g_st.hw_rx_sym   += gem_rd(XEMACPS_RXSYMBCNT_OFFSET);
    g_st.hw_rx_align += gem_rd(XEMACPS_RXALIGNCNT_OFFSET);
    g_st.hw_rx_res   += gem_rd(XEMACPS_RXRESERRCNT_OFFSET);
    g_st.hw_rx_ovr   += gem_rd(XEMACPS_RXORCNT_OFFSET);
}

int lsdr_eth_init(const u8 mac[6])
{
    u32 i, v;

    g_ready = 0;
    memset(&g_link, 0, sizeof(g_link));
    memset(&g_st, 0, sizeof(g_st));
    memcpy(g_mac, mac, 6);

    if (phy_find(&g_link.phy_addr, &g_link.phy_id) != XST_SUCCESS)
        return XST_DEVICE_NOT_FOUND;

    /* divisori del clock TX lasciati da ps7_init (configurazione a 1 Gb/s) */
    v = Xil_In32(SLCR_GEM0_CLK);
    g_div0_1g = (v >> 8) & 0x3FU;
    g_div1_1g = (v >> 20) & 0x3FU;

    /* zona descrittori/buffer non in cache (una sezione da 1 MB) */
    Xil_DCacheFlush();
    Xil_SetTlbAttributes(LSDR_ETH_MEM_ADDR, NORM_NONCACHE);

    /* fermo RX/TX, MDIO resta attivo, statistiche azzerate */
    gem_wr(XEMACPS_NWCTRL_OFFSET, XEMACPS_NWCTRL_MDEN_MASK);
    gem_wr(XEMACPS_NWCTRL_OFFSET, XEMACPS_NWCTRL_MDEN_MASK | XEMACPS_NWCTRL_STATCLR_MASK);
    gem_wr(XEMACPS_TXSR_OFFSET, XEMACPS_SR_ALL_MASK);
    gem_wr(XEMACPS_RXSR_OFFSET, XEMACPS_SR_ALL_MASK);
    gem_wr(XEMACPS_IDR_OFFSET, XEMACPS_IXR_ALL_MASK);
    gem_wr(XEMACPS_ISR_OFFSET, gem_rd(XEMACPS_ISR_OFFSET));
    gem_wr(XEMACPS_RXQBASE_OFFSET, 0U);
    gem_wr(XEMACPS_TXQBASE_OFFSET, 0U);
    for (i = XEMACPS_OCTTXL_OFFSET; i < XEMACPS_LAST_OFFSET; i += 4U)
        (void)gem_rd(i);

    /* configurazione: divisore MDC invariato, 1 Gb/s full duplex di partenza,
       frame fino a 1536 byte, FCS tolto in ricezione, broadcast accettati */
    v = gem_rd(XEMACPS_NWCFG_OFFSET) & XEMACPS_NWCFG_MDCCLKDIV_MASK;
    v |= XEMACPS_NWCFG_1000_MASK | XEMACPS_NWCFG_FDEN_MASK | XEMACPS_NWCFG_1536RXEN_MASK |
         XEMACPS_NWCFG_FCSREM_MASK;
    gem_wr(XEMACPS_NWCFG_OFFSET, v);

    /* indirizzo MAC (specifico 1): parte bassa poi alta, che lo attiva */
    gem_wr(XEMACPS_HASHL_OFFSET, 0U);
    gem_wr(XEMACPS_HASHH_OFFSET, 0U);
    for (i = 2U; i <= 4U; i++) {
        gem_wr(XEMACPS_LADDR1L_OFFSET + (i - 1U) * 8U, 0U);
        gem_wr(XEMACPS_LADDR1H_OFFSET + (i - 1U) * 8U, 0U);
    }
    gem_wr(XEMACPS_LADDR1L_OFFSET, (u32)mac[0] | ((u32)mac[1] << 8) | ((u32)mac[2] << 16) | ((u32)mac[3] << 24));
    gem_wr(XEMACPS_LADDR1H_OFFSET, (u32)mac[4] | ((u32)mac[5] << 8));

    /* DMA: buffer RX da 1536 byte, memorie interne intere, burst INCR16 */
    gem_wr(XEMACPS_DMACR_OFFSET,
           ((LSDR_ETH_BUF_SIZE / 64U) << XEMACPS_DMACR_RXBUF_SHIFT) |
           XEMACPS_DMACR_RXSIZE_MASK | XEMACPS_DMACR_TXSIZE_MASK | XEMACPS_DMACR_INCR16_AHB_BURST);

    /* descrittori RX: tutti al GEM; TX: tutti "usati" (fermano il DMA) */
    for (i = 0; i < LSDR_ETH_RX_N; i++) {
        rxbd[i].ctrl = 0U;
        rxbd[i].addr = ((u32)rxbuf(i) & XEMACPS_RXBUF_ADD_MASK) |
                       (i == LSDR_ETH_RX_N - 1U ? XEMACPS_RXBUF_WRAP_MASK : 0U);
    }
    for (i = 0; i < LSDR_ETH_TX_N; i++) {
        txbd[i].addr = (u32)txbuf(i);
        txbd[i].ctrl = XEMACPS_TXBUF_USED_MASK | (i == LSDR_ETH_TX_N - 1U ? XEMACPS_TXBUF_WRAP_MASK : 0U);
    }
    dsb();
    g_rx_idx = 0;
    g_tx_head = g_tx_tail = 0;
    gem_wr(XEMACPS_RXQBASE_OFFSET, MEM_RXBD);
    gem_wr(XEMACPS_TXQBASE_OFFSET, MEM_TXBD);

    gem_wr(XEMACPS_NWCTRL_OFFSET, XEMACPS_NWCTRL_MDEN_MASK | XEMACPS_NWCTRL_RXEN_MASK | XEMACPS_NWCTRL_TXEN_MASK);

    g_ready = 1;
    XTime_GetTime(&g_t_link);
    link_check();
    return XST_SUCCESS;
}

int lsdr_eth_ready(void) { return g_ready; }
void lsdr_eth_set_rx_cb(lsdr_eth_rx_cb cb) { g_rx_cb = cb; }
void lsdr_eth_set_link_cb(lsdr_eth_link_cb cb) { g_link_cb = cb; }
void lsdr_eth_get_mac(u8 mac[6]) { memcpy(mac, g_mac, 6); }
void lsdr_eth_get_link(lsdr_eth_link_t *l) { *l = g_link; }

void lsdr_eth_get_stats(lsdr_eth_stats_t *s)
{
    if (g_ready)
        hw_stats_accumulate();
    *s = g_st;
}

void lsdr_eth_clear_stats(void)
{
    if (g_ready)
        hw_stats_accumulate();
    memset(&g_st, 0, sizeof(g_st));
}

/* ------------------------------------------------------------------------ */
/* Trasmissione                                                              */
/* ------------------------------------------------------------------------ */

/* per ogni frame in coda: numero di descrittori e callback di completamento (sul primo descrittore) */
static u8  g_tx_nseg[LSDR_ETH_TX_N];
static lsdr_eth_tx_done_cb g_tx_cb[LSDR_ETH_TX_N];
static u32 g_tx_cookie[LSDR_ETH_TX_N];

static void tx_reclaim(void)
{
    u32 c, n, k, j;
    while (g_tx_tail != g_tx_head) {
        c = txbd[g_tx_tail].ctrl;
        if (!(c & XEMACPS_TXBUF_USED_MASK))
            break;
        if (c & (XEMACPS_TXBUF_RETRY_MASK | XEMACPS_TXBUF_URUN_MASK | XEMACPS_TXBUF_EXH_MASK))
            g_st.tx_err++;
        n = g_tx_nseg[g_tx_tail] ? g_tx_nseg[g_tx_tail] : 1U;
        /* il GEM marca "usato" solo il primo descrittore del frame: gli altri li marca il software,
           cosi' fanno da fermo quando la coda ci ritorna sopra */
        for (k = 1; k < n; k++) {
            j = (g_tx_tail + k) % LSDR_ETH_TX_N;
            txbd[j].ctrl = XEMACPS_TXBUF_USED_MASK | (j == LSDR_ETH_TX_N - 1U ? XEMACPS_TXBUF_WRAP_MASK : 0U);
        }
        if (g_tx_cb[g_tx_tail] != NULL)
            g_tx_cb[g_tx_tail](g_tx_cookie[g_tx_tail]);
        g_tx_tail = (g_tx_tail + n) % LSDR_ETH_TX_N;
    }
}

static u32 tx_free(void)
{
    /* resta sempre un descrittore "usato" dopo l'ultimo in coda */
    return (g_tx_tail + LSDR_ETH_TX_N - g_tx_head - 1U) % LSDR_ETH_TX_N;
}

u8 *lsdr_eth_tx_alloc(void)
{
    return lsdr_eth_tx_sg_alloc(1);
}

u8 *lsdr_eth_tx_sg_alloc(u32 nseg)
{
    if (!g_ready || !g_link.up || nseg == 0 || nseg > LSDR_ETH_MAX_SEG)
        return NULL;
    tx_reclaim();
    if (tx_free() < nseg) {
        g_st.tx_full++;
        return NULL;
    }
    return txbuf(g_tx_head);
}

static u32 bd_ctrl(u32 i, u32 len, int last)
{
    return (len & XEMACPS_TXBUF_LEN_MASK) | (last ? XEMACPS_TXBUF_LAST_MASK : 0U) |
           (i == LSDR_ETH_TX_N - 1U ? XEMACPS_TXBUF_WRAP_MASK : 0U);
}

int lsdr_eth_tx_sg_send(u8 *hdr, u32 hdr_len, const u32 *addr, const u32 *len, u32 n,
                        lsdr_eth_tx_done_cb cb, u32 cookie)
{
    u32 h = g_tx_head, k, i, tot = hdr_len;

    if (hdr != txbuf(h) || n + 1U > LSDR_ETH_MAX_SEG || tx_free() < n + 1U || hdr_len == 0)
        return XST_INVALID_PARAM;
    for (k = 0; k < n; k++)
        tot += len[k];
    if (tot > LSDR_ETH_BUF_SIZE - 4U || tot < 60U)
        return XST_INVALID_PARAM;
    /* prima i descrittori successivi, per ultimo il primo: il GEM puo' leggere la coda in qualsiasi momento */
    for (k = 0; k < n; k++) {
        i = (h + 1U + k) % LSDR_ETH_TX_N;
        txbd[i].addr = addr[k];
        txbd[i].ctrl = bd_ctrl(i, len[k], k == n - 1U);
    }
    g_tx_nseg[h] = (u8)(n + 1U);
    g_tx_cb[h] = cb;
    g_tx_cookie[h] = cookie;
    txbd[h].addr = (u32)hdr;
    dsb();
    txbd[h].ctrl = bd_ctrl(h, hdr_len, n == 0);
    dsb();
    g_tx_head = (h + n + 1U) % LSDR_ETH_TX_N;
    gem_wr(XEMACPS_NWCTRL_OFFSET, gem_rd(XEMACPS_NWCTRL_OFFSET) | XEMACPS_NWCTRL_STARTTX_MASK);
    g_st.tx_frames++;
    return XST_SUCCESS;
}

int lsdr_eth_tx_send(u8 *buf, u32 len)
{
    if (buf != txbuf(g_tx_head) || len > LSDR_ETH_BUF_SIZE - 4U)
        return XST_INVALID_PARAM;
    if (len < 60U) {
        memset(buf + len, 0, 60U - len);
        len = 60U;
    }
    return lsdr_eth_tx_sg_send(buf, len, NULL, NULL, 0, NULL, 0);
}

u32 lsdr_eth_tx_inflight(void)
{
    return LSDR_ETH_TX_N - 1U - tx_free();
}

/* ------------------------------------------------------------------------ */
/* Servizio                                                                  */
/* ------------------------------------------------------------------------ */

void lsdr_eth_poll(void)
{
    XTime now;
    u32 n, a, c, rsr, tsr;

    if (!g_ready)
        return;

    for (n = 0; n < LSDR_ETH_RX_N; n++) {
        gem_bd_t *d = &rxbd[g_rx_idx];
        a = d->addr;
        if (!(a & XEMACPS_RXBUF_NEW_MASK))
            break;
        c = d->ctrl;
        if ((c & (XEMACPS_RXBUF_SOF_MASK | XEMACPS_RXBUF_EOF_MASK)) ==
            (XEMACPS_RXBUF_SOF_MASK | XEMACPS_RXBUF_EOF_MASK)) {
            g_st.rx_frames++;
            if (g_rx_cb != NULL)
                g_rx_cb(rxbuf(g_rx_idx), c & XEMACPS_RXBUF_LEN_MASK);
        } else {
            g_st.rx_bad_desc++;
        }
        d->ctrl = 0U;
        dsb();
        d->addr = a & ~XEMACPS_RXBUF_NEW_MASK;      /* restituito al GEM, wrap invariato */
        g_rx_idx = (g_rx_idx + 1U) % LSDR_ETH_RX_N;
    }

    rsr = gem_rd(XEMACPS_RXSR_OFFSET);
    if (rsr & (XEMACPS_RXSR_BUFFNA_MASK | XEMACPS_RXSR_RXOVR_MASK)) {
        if (rsr & XEMACPS_RXSR_BUFFNA_MASK) g_st.rx_bna++;
        if (rsr & XEMACPS_RXSR_RXOVR_MASK)  g_st.rx_ovr++;
        gem_wr(XEMACPS_RXSR_OFFSET, rsr);
    }
    tsr = gem_rd(XEMACPS_TXSR_OFFSET) & ~XEMACPS_TXSR_TXGO_MASK;
    if (tsr) {
        if (tsr & XEMACPS_TXSR_HRESPNOK_MASK) g_st.tx_err++;
        gem_wr(XEMACPS_TXSR_OFFSET, tsr);
    }
    tx_reclaim();

    XTime_GetTime(&now);
    if (now - g_t_link >= (XTime)COUNTS_PER_SECOND * LINK_CHECK_MS / 1000U) {
        g_t_link = now;
        link_check();
    }
}
