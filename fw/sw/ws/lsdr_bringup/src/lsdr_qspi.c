/*
 * lsdr_qspi.c - accesso alla flash QSPI con il driver XQspiPs in modo manuale, I/O singolo (vedi lsdr_qspi.h)
 */
#include <string.h>
#include "xparameters.h"
#include "xqspips.h"
#include "sleep.h"
#include "lsdr_qspi.h"

#define OVH          4U                 /* comando + 3 byte di indirizzo */
#define CMD_WREN     0x06U
#define CMD_RDSR     0x05U
#define CMD_WRSR     0x01U
#define CMD_RDID     0x9FU
#define CMD_READ     0x03U
#define CMD_PP       0x02U
#define CMD_SE64     0xD8U
#define SR_WIP       0x01U
#define SR_BP_MASK   0x3CU

static XQspiPs g_q;
static int g_ready;
static uint32_t g_id, g_cap;
static uint8_t g_tx[OVH + QSPI_MAX_RW + 8] __attribute__((aligned(4)));
static uint8_t g_rx[OVH + QSPI_MAX_RW + 8] __attribute__((aligned(4)));

/* Il driver XQspiPs (>= 3.7), se il buffer di ricezione non e' NULL, dopo i primi 4 byte (comando + indirizzo)
 * trasmette dummy 0xFF al posto dei dati: per le scritture il buffer RX deve essere NULL. */
static int xfer(uint32_t n)
{
    return XQspiPs_PolledTransfer(&g_q, g_tx, g_rx, n) == XST_SUCCESS ? 0 : QERR_XFER;
}

static int xfer_tx(uint32_t n)
{
    return XQspiPs_PolledTransfer(&g_q, g_tx, NULL, n) == XST_SUCCESS ? 0 : QERR_XFER;
}

static int rdsr(uint8_t *sr)
{
    g_tx[0] = CMD_RDSR; g_tx[1] = 0xFF;
    if (xfer(2)) return QERR_XFER;
    *sr = g_rx[1];
    return 0;
}

static int wren(void)
{
    g_tx[0] = CMD_WREN;
    return xfer(1);
}

static int wait_idle(uint32_t timeout_ms)
{
    uint32_t t;
    uint8_t sr;
    for (t = 0; t < timeout_ms * 5U; t++) {         /* un giro ogni ~200 us */
        if (rdsr(&sr)) return QERR_XFER;
        if (!(sr & SR_WIP)) return 0;
        usleep(200);
    }
    return QERR_TIMEOUT;
}

static void put_addr(uint32_t a)
{
    g_tx[1] = (uint8_t)(a >> 16);
    g_tx[2] = (uint8_t)(a >> 8);
    g_tx[3] = (uint8_t)a;
}

static int q_init(void)
{
    XQspiPs_Config *cfg;
    uint8_t sr;
    int r;

    if (g_ready) return 0;
    cfg = XQspiPs_LookupConfig(XPAR_PS7_QSPI_0_DEVICE_ID);
    if (!cfg) return QERR_INIT;
    if (XQspiPs_CfgInitialize(&g_q, cfg, cfg->BaseAddress) != XST_SUCCESS) return QERR_INIT;
    XQspiPs_SetOptions(&g_q, XQSPIPS_MANUAL_START_OPTION | XQSPIPS_FORCE_SSELECT_OPTION | XQSPIPS_HOLD_B_DRIVE_OPTION);
    XQspiPs_SetClkPrescaler(&g_q, XQSPIPS_CLK_PRESCALE_8);
    XQspiPs_SetSlaveSelect(&g_q);

    g_tx[0] = CMD_RDID; g_tx[1] = g_tx[2] = g_tx[3] = 0xFF;
    if (xfer(4)) return QERR_XFER;
    g_id = ((uint32_t)g_rx[1] << 16) | ((uint32_t)g_rx[2] << 8) | g_rx[3];
    if (g_rx[1] == 0x00 || g_rx[1] == 0xFF || g_rx[3] < 16 || g_rx[3] > 28) return QERR_ID;
    g_cap = 1U << (g_rx[3] > 24 ? 24 : g_rx[3]);         /* con indirizzi a 3 byte si vedono 16 MB al massimo */

    /* toglie la protezione a blocchi, se c'e' */
    if ((r = rdsr(&sr)) != 0) return r;
    if (sr & SR_BP_MASK) {
        if ((r = wren()) != 0) return r;
        g_tx[0] = CMD_WRSR; g_tx[1] = 0x00;
        if ((r = xfer(2)) != 0) return r;
        if ((r = wait_idle(500)) != 0) return r;
        if ((r = rdsr(&sr)) != 0) return r;
        if (sr & SR_BP_MASK) return QERR_PROTECT;
    }
    g_ready = 1;
    return 0;
}

static int range_ok(uint32_t off, uint32_t len)
{
    uint32_t lim = g_cap < QSPI_LIMIT ? g_cap : QSPI_LIMIT;
    return len != 0 && off < lim && len <= lim - off;
}

int lsdr_qspi_info(uint32_t w[3])
{
    int r = q_init();
    uint8_t sr = 0;
    if (r) return r;
    rdsr(&sr);
    w[0] = g_id; w[1] = g_cap; w[2] = sr;
    return 0;
}

int lsdr_qspi_read(uint32_t off, uint8_t *buf, uint32_t len)
{
    int r = q_init();
    if (r) return r;
    if (len > QSPI_MAX_RW || !range_ok(off, len)) return QERR_RANGE;
    g_tx[0] = CMD_READ;
    put_addr(off);
    memset(g_tx + OVH, 0xFF, len);
    if (xfer(OVH + len)) return QERR_XFER;
    memcpy(buf, g_rx + OVH, len);
    return 0;
}

int lsdr_qspi_erase(uint32_t off, uint32_t len)
{
    int r = q_init();
    uint32_t a;
    uint8_t chk[16];
    uint32_t i;
    if (r) return r;
    if ((off | len) & (QSPI_SECTOR - 1U)) return QERR_ALIGN;
    if (!range_ok(off, len)) return QERR_RANGE;
    for (a = off; a < off + len; a += QSPI_SECTOR) {
        if ((r = wren()) != 0) return r;
        g_tx[0] = CMD_SE64;
        put_addr(a);
        if ((r = xfer(OVH)) != 0) return r;
        if ((r = wait_idle(12000)) != 0) return r;
        if ((r = lsdr_qspi_read(a, chk, sizeof(chk))) != 0) return r;
        for (i = 0; i < sizeof(chk); i++)
            if (chk[i] != 0xFF) return QERR_PROTECT;     /* non si e' cancellata: protezione o flash non scrivibile */
    }
    return 0;
}

int lsdr_qspi_write(uint32_t off, const uint8_t *buf, uint32_t len)
{
    int r = q_init();
    uint32_t pos = 0, n, vb;
    static uint8_t back[QSPI_MAX_RW];
    if (r) return r;
    if (len > QSPI_MAX_RW || !range_ok(off, len)) return QERR_RANGE;
    while (pos < len) {
        n = 256U - ((off + pos) & 255U);
        if (n > len - pos) n = len - pos;
        if ((r = wren()) != 0) return r;
        g_tx[0] = CMD_PP;
        put_addr(off + pos);
        memcpy(g_tx + OVH, buf + pos, n);
        if ((r = xfer_tx(OVH + n)) != 0) return r;
        if ((r = wait_idle(100)) != 0) return r;
        pos += n;
    }
    for (pos = 0; pos < len; pos += vb) {                  /* rilettura e confronto */
        vb = len - pos;
        if ((r = lsdr_qspi_read(off + pos, back + pos, vb)) != 0) return r;
    }
    return memcmp(back, buf, len) ? QERR_VERIFY : 0;
}

int lsdr_qspi_crc(uint32_t off, uint32_t len, uint32_t *crc)
{
    int r = q_init();
    uint32_t c = 0xFFFFFFFFU, pos = 0, n, i;
    uint8_t b[QSPI_MAX_RW];
    uint32_t k;
    if (r) return r;
    if (!range_ok(off, len)) return QERR_RANGE;
    while (pos < len) {
        n = len - pos;
        if (n > QSPI_MAX_RW) n = QSPI_MAX_RW;
        if ((r = lsdr_qspi_read(off + pos, b, n)) != 0) return r;
        for (i = 0; i < n; i++) {
            c ^= b[i];
            for (k = 0; k < 8; k++)
                c = (c >> 1) ^ (0xEDB88320U & (0U - (c & 1U)));
        }
        pos += n;
    }
    *crc = ~c;
    return 0;
}
