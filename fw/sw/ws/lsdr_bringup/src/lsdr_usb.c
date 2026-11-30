/*
 * lsdr_usb.c - USB OTG device bare-metal (driver Xilinx xusbps)
 *
 * Passo 3.2/3.3: enumerazione + protocollo comandi su bulk EP1.
 * Tutto in interrupt; l'ISR non stampa, aggiorna solo contatori.
 */
#include <string.h>
#include "xparameters.h"
#include "xusbps.h"
#include "xscugic.h"
#include "xgpiops.h"
#include "xil_exception.h"
#include "xil_cache.h"
#include "sleep.h"
#include "lsdr_usb.h"
#include "lsdr_regs.h"
#include "lsdr_stream.h"

#define MIO_USB_RESETN   47
#define USB_MEM_SIZE     (64 * 1024)
#define EP_BULK          1
#define EP_BULK_MPS      512
/* prova: 0 = dispositivo come nel firmware 0.9 (solo EP1), senza endpoint dello streaming */
#ifndef LSDR_USB_WITH_STREAM
#define LSDR_USB_WITH_STREAM 1
#endif
#define EP_STREAM        2
#define ST_CHUNK         16384u     /* un dTD per trasferimento */
#define ST_MAXQ          6u         /* trasferimenti in coda su EP2 (al massimo 2 dTD ciascuno) */
#define VENDOR_CODE_MSOS 0x21

/* Richieste standard */
#define REQ_GET_STATUS        0x00
#define REQ_CLEAR_FEATURE     0x01
#define REQ_SET_FEATURE       0x03
#define REQ_SET_ADDRESS       0x05
#define REQ_GET_DESCRIPTOR    0x06
#define REQ_GET_CONFIGURATION 0x08
#define REQ_SET_CONFIGURATION 0x09
#define REQ_GET_INTERFACE     0x0A
#define REQ_SET_INTERFACE     0x0B

#define ALIGN32 __attribute__((aligned(32)))

static XScuGic g_gic;
static XUsbPs  g_usb;
static XGpioPs g_gpio;
static int     g_running;

static u8 g_dma[USB_MEM_SIZE] __attribute__((aligned(4096)));
static u8 g_reply[256] ALIGN32;

static volatile lsdr_usb_stat_t g_st;
/* diagnostica dell'enumerazione */
static volatile u32 d_isr, d_ui, d_setup, d_gsd_fail, d_last_sts, d_max_setupstat;

/* ------------------------------------------------------------------ */
/* Descrittori                                                         */
/* ------------------------------------------------------------------ */
static const u8 DEV_DESC[18] ALIGN32 = {
    18, 1,                      /* bLength, DEVICE */
    0x00, 0x02,                 /* bcdUSB 2.00 */
    0xFF, 0x00, 0x00,           /* class/sub/proto: vendor */
    64,                         /* bMaxPacketSize0 */
    LSDR_USB_VID & 0xFF, LSDR_USB_VID >> 8,
    LSDR_USB_PID & 0xFF, LSDR_USB_PID >> 8,
    0x01, 0x00,                 /* bcdDevice */
    1, 2, 3,                    /* iManufacturer, iProduct, iSerial */
    1                           /* bNumConfigurations */
};

static const u8 QUAL_DESC[10] ALIGN32 = {
    10, 6, 0x00, 0x02, 0xFF, 0x00, 0x00, 64, 1, 0
};

#if LSDR_USB_WITH_STREAM
static const u8 CFG_DESC[39] ALIGN32 = {
    9, 2, 39, 0, 1, 1, 0, 0xC0, 50,             /* configurazione */
    9, 4, 0, 0, 3, 0xFF, 0x00, 0x00, 0,         /* interfaccia 0 */
    7, 5, 0x01, 0x02, EP_BULK_MPS & 0xFF, EP_BULK_MPS >> 8, 0, /* OUT comandi */
    7, 5, 0x81, 0x02, EP_BULK_MPS & 0xFF, EP_BULK_MPS >> 8, 0, /* IN  risposte */
    7, 5, 0x82, 0x02, EP_BULK_MPS & 0xFF, EP_BULK_MPS >> 8, 0  /* IN  streaming */
};
#else
static const u8 CFG_DESC[32] ALIGN32 = {
    9, 2, 32, 0, 1, 1, 0, 0xC0, 50,
    9, 4, 0, 0, 2, 0xFF, 0x00, 0x00, 0,
    7, 5, 0x01, 0x02, EP_BULK_MPS & 0xFF, EP_BULK_MPS >> 8, 0,
    7, 5, 0x81, 0x02, EP_BULK_MPS & 0xFF, EP_BULK_MPS >> 8, 0
};
#endif

static const u8 STR_LANG[4] ALIGN32 = { 4, 3, 0x09, 0x04 };

/* stringa ASCII -> descrittore UTF-16 in out; ritorna lunghezza */
static u32 make_str(u8 *out, const char *s)
{
    u32 n = 2;
    while (*s && n < 120) { out[n++] = (u8)*s++; out[n++] = 0; }
    out[0] = (u8)n;
    out[1] = 3;
    return n;
}

/* MS OS 1.0: string descriptor 0xEE */
static u32 make_msos_string(u8 *out)
{
    static const char sig[] = "MSFT100";
    u32 n = 2, i;
    for (i = 0; i < 7; i++) { out[n++] = (u8)sig[i]; out[n++] = 0; }
    out[n++] = VENDOR_CODE_MSOS;
    out[n++] = 0;
    out[0] = (u8)n;     /* 18 */
    out[1] = 3;
    return n;
}

/* Extended Compat ID (wIndex = 4): lega WinUSB all'interfaccia 0 */
static u32 make_compat_id(u8 *out)
{
    memset(out, 0, 40);
    out[0] = 40;                /* dwLength */
    out[4] = 0x00; out[5] = 0x01;   /* bcdVersion 1.00 */
    out[6] = 0x04;              /* wIndex */
    out[8] = 1;                 /* bCount */
    out[16] = 0;                /* bFirstInterfaceNumber */
    out[17] = 1;                /* reserved */
    memcpy(&out[18], "WINUSB", 6);
    return 40;
}

/* Extended Properties (wIndex = 5): DeviceInterfaceGUID */
static const char GUID_STR[] = "{A8F5C1D2-3B47-4E69-8C0A-7D1E2F9B6A35}";

static u32 put_utf16z(u8 *p, const char *s)
{
    u32 n = 0;
    while (*s) { p[n++] = (u8)*s++; p[n++] = 0; }
    p[n++] = 0; p[n++] = 0;
    return n;
}

static u32 make_ext_props(u8 *out)
{
    static const char name[] = "DeviceInterfaceGUID";
    u32 name_len = (u32)(strlen(name) + 1) * 2;     /* 40 */
    u32 data_len = (u32)(strlen(GUID_STR) + 1) * 2; /* 78 */
    u32 prop_len = 4 + 4 + 2 + name_len + 4 + data_len;
    u32 total = 10 + prop_len;
    u32 n;

    memset(out, 0, total);
    out[0] = (u8)total; out[1] = (u8)(total >> 8);
    out[4] = 0x00; out[5] = 0x01;       /* bcdVersion */
    out[6] = 0x05;                      /* wIndex */
    out[8] = 1;                         /* wCount */
    n = 10;
    out[n] = (u8)prop_len; out[n + 1] = (u8)(prop_len >> 8); n += 4; /* dwSize */
    out[n] = 1; n += 4;                 /* REG_SZ */
    out[n] = (u8)name_len; n += 2;
    n += put_utf16z(&out[n], name);
    out[n] = (u8)data_len; n += 4;
    n += put_utf16z(&out[n], GUID_STR);
    return n;
}

/* ------------------------------------------------------------------ */
/* EP0                                                                 */
/* ------------------------------------------------------------------ */
static void ep0_stall(XUsbPs *u)
{
    XUsbPs_EpStall(u, 0, XUSBPS_EP_DIRECTION_IN | XUSBPS_EP_DIRECTION_OUT);
}

static void ep0_ack(XUsbPs *u)
{
    XUsbPs_EpBufferSend(u, 0, NULL, 0);
}

static void ep0_reply(XUsbPs *u, const u8 *p, u32 len, u32 wlen)
{
    if (len > wlen) len = wlen;
    if (len > sizeof(g_reply)) len = sizeof(g_reply);
    memcpy(g_reply, p, len);
    if (XUsbPs_EpBufferSend(u, 0, g_reply, len) != XST_SUCCESS)
        ep0_stall(u);
}

static void bulk_enable(XUsbPs *u)
{
    XUsbPs_EpEnable(u, EP_BULK, XUSBPS_EP_DIRECTION_OUT);
    XUsbPs_EpEnable(u, EP_BULK, XUSBPS_EP_DIRECTION_IN);
    XUsbPs_SetBits(u, XUSBPS_EPCR1_OFFSET,
                   XUSBPS_EPCR_TXT_BULK_MASK | XUSBPS_EPCR_RXT_BULK_MASK |
                   XUSBPS_EPCR_TXR_MASK | XUSBPS_EPCR_RXR_MASK);
#if LSDR_USB_WITH_STREAM
    XUsbPs_EpEnable(u, EP_STREAM, XUSBPS_EP_DIRECTION_IN);
    XUsbPs_SetBits(u, XUSBPS_EPCR2_OFFSET, XUSBPS_EPCR_TXT_BULK_MASK | XUSBPS_EPCR_TXR_MASK);
#endif
    XUsbPs_EpPrime(u, EP_BULK, XUSBPS_EP_DIRECTION_OUT);
}

static void get_descriptor(XUsbPs *u, const XUsbPs_SetupData *sd)
{
    u8  type = (u8)(sd->wValue >> 8);
    u8  idx  = (u8)(sd->wValue & 0xFF);
    u8  tmp[128];
    u32 n;

    switch (type) {
    case 1:  ep0_reply(u, DEV_DESC,  sizeof DEV_DESC,  sd->wLength); break;
    case 6:  ep0_reply(u, QUAL_DESC, sizeof QUAL_DESC, sd->wLength); break;
    case 2:  ep0_reply(u, CFG_DESC,  sizeof CFG_DESC,  sd->wLength); break;
    case 3:
        if (idx == 0)         { ep0_reply(u, STR_LANG, 4, sd->wLength); break; }
        if (idx == 0xEE)      n = make_msos_string(tmp);
        else if (idx == 1)    n = make_str(tmp, "Tornado Laboratori");
        else if (idx == 2)    n = make_str(tmp, "LibreSDR");
        else if (idx == 3)    n = make_str(tmp, "LSDR0001");
        else { ep0_stall(u); break; }
        ep0_reply(u, tmp, n, sd->wLength);
        break;
    default:
        ep0_stall(u);       /* es. other-speed config */
        break;
    }
}

static void std_request(XUsbPs *u, const XUsbPs_SetupData *sd)
{
    u8 tmp[4] = { 0, 0, 0, 0 };

    g_st.last_req = sd->bRequest;

    switch (sd->bRequest) {
    case REQ_GET_STATUS:
        if ((sd->bmRequestType & 0x1F) == 0) tmp[0] = 0x01;     /* self powered */
        ep0_reply(u, tmp, 2, sd->wLength);
        break;
    case REQ_SET_ADDRESS:
        XUsbPs_SetDeviceAddress(u, (u8)sd->wValue);
        ep0_ack(u);
        break;
    case REQ_GET_DESCRIPTOR:
        get_descriptor(u, sd);
        break;
    case REQ_GET_CONFIGURATION:
        tmp[0] = g_st.config;
        ep0_reply(u, tmp, 1, sd->wLength);
        break;
    case REQ_SET_CONFIGURATION:
        if ((sd->wValue & 0xFF) == 1) {
            g_st.config = 1;
            bulk_enable(u);
            ep0_ack(u);
        } else if ((sd->wValue & 0xFF) == 0) {
            g_st.config = 0;
            ep0_ack(u);
        } else {
            ep0_stall(u);
        }
        break;
    case REQ_GET_INTERFACE:
        ep0_reply(u, tmp, 1, sd->wLength);
        break;
    case REQ_SET_INTERFACE:
        if (sd->wValue == 0) ep0_ack(u); else ep0_stall(u);
        break;
    case REQ_CLEAR_FEATURE:
    case REQ_SET_FEATURE:
        /* ENDPOINT_HALT sull'EP bulk */
        if ((sd->bmRequestType & 0x1F) == 2 && sd->wValue == 0 &&
            ((sd->wIndex & 0x0F) == EP_BULK || (sd->wIndex & 0x8F) == (0x80 | EP_STREAM))) {
            u8 epn = (u8)(sd->wIndex & 0x0F);
            u8 dir = (sd->wIndex & 0x80) ? XUSBPS_EP_DIRECTION_IN
                                         : XUSBPS_EP_DIRECTION_OUT;
            if (sd->bRequest == REQ_CLEAR_FEATURE) {
                XUsbPs_EpUnStall(u, epn, dir);
                XUsbPs_SetBits(u, (epn == EP_STREAM) ? XUSBPS_EPCR2_OFFSET : XUSBPS_EPCR1_OFFSET,
                               (dir == XUSBPS_EP_DIRECTION_IN) ?
                               XUSBPS_EPCR_TXR_MASK : XUSBPS_EPCR_RXR_MASK);
            } else {
                XUsbPs_EpStall(u, epn, dir);
            }
        }
        ep0_ack(u);
        break;
    default:
        ep0_stall(u);
        break;
    }
}

static void vendor_request(XUsbPs *u, const XUsbPs_SetupData *sd)
{
    u8 tmp[160];
    u32 n;

    /* MS OS 1.0: richiesta 0x21 device-to-host, wIndex 4 (compat) o 5 (props) */
    if (sd->bRequest == VENDOR_CODE_MSOS && (sd->bmRequestType & 0x80)) {
        if (sd->wIndex == 0x0004)      n = make_compat_id(tmp);
        else if (sd->wIndex == 0x0005) n = make_ext_props(tmp);
        else { ep0_stall(u); return; }
        ep0_reply(u, tmp, n, sd->wLength);
        return;
    }
    ep0_stall(u);   /* comandi LSDR: passo successivo */
}

static void ep0_handler(void *ref, u8 ep, u8 ev, void *data)
{
    XUsbPs *u = (XUsbPs *)ref;
    XUsbPs_SetupData sd;
    u8 *buf; u32 len, h;
    (void)data;

    if (ev == XUSBPS_EP_EVENT_SETUP_DATA_RECEIVED) {
        if (XUsbPs_EpGetSetupData(u, ep, &sd) != XST_SUCCESS) { d_gsd_fail++; return; }
        g_st.setup_cnt++;
        switch (sd.bmRequestType & 0x60) {
        case 0x00: std_request(u, &sd);    break;
        case 0x40: vendor_request(u, &sd); break;
        default:   ep0_stall(u);           break;
        }
    } else if (ev == XUSBPS_EP_EVENT_DATA_RX) {
        /* status stage OUT a lunghezza zero */
        if (XUsbPs_EpBufferReceive(u, ep, &buf, &len, &h) == XST_SUCCESS)
            XUsbPs_EpBufferRelease(h);
    }
}

/* ------------------------------------------------------------------ */
/* EP1 bulk: protocollo comandi richiesta/risposta                     */
/* ------------------------------------------------------------------ */
static u8 g_rsp[LSDR_USB_HDR + LSDR_USB_MAX_RD_WORDS * 4] ALIGN32;

static inline u32 rd32le(const u8 *p)
{
    return (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) | ((u32)p[3] << 24);
}

static inline void wr32le(u8 *p, u32 v)
{
    p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24);
}

static void send_rsp(XUsbPs *u, u8 cmd, u8 seq, u32 status, u32 nbytes)
{
    g_rsp[0] = LSDR_USB_MAGIC & 0xFF;
    g_rsp[1] = LSDR_USB_MAGIC >> 8;
    g_rsp[2] = cmd;
    g_rsp[3] = seq;
    wr32le(&g_rsp[4], status);
    wr32le(&g_rsp[8], nbytes);
    if (XUsbPs_EpBufferSendWithZLT(u, EP_BULK, g_rsp, LSDR_USB_HDR + nbytes) == XST_SUCCESS)
        g_st.tx_cnt++;
    else
        g_st.err_cnt++;
}

/* ------------------------------------------------------------------ */
/* EP2 bulk IN: streaming dal buffer circolare in DDR, senza copie      */
/* ------------------------------------------------------------------ */
static volatile u32 s_on;               /* invio dei nuovi dati abilitato */
static u32 s_sent, s_done;              /* contatori di byte (come WP/RP del PL) */
static u32 s_qlen[8];                   /* trasferimenti in coda: lunghezza e dTD rimasti */
static u8  s_qdtd[8];
static u32 s_qh, s_qt, s_qn;

/* mette in coda nuovi trasferimenti; da chiamare con gli interrupt USB bloccati o dall'ISR */
static void st_pump(XUsbPs *u)
{
    u32 wp, avail, off, len, size = lsdr_stream_ring_size();
    int zlt, r;

    if (!s_on || g_st.config == 0)
        return;
    wp = lsdr_stream_wp();
    while (s_qn < ST_MAXQ) {
        avail = wp - s_sent;
        if (avail == 0)
            break;
        off = s_sent & (size - 1U);
        len = avail;
        if (len > ST_CHUNK) len = ST_CHUNK;
        if (len > size - off) len = size - off;
        zlt = 0;
        if (len == avail && len < ST_CHUNK) {
            /* coda dei dati disponibili: si aspetta di accumularne altri finche' ci sono trasferimenti
               in volo; altrimenti si invia chiudendo con pacchetto corto o ZLP, cosi' la lettura del PC
               termina subito anche a flusso basso */
            if (s_qn > 0)
                break;
            zlt = 1;
        }
        r = zlt ? XUsbPs_EpBufferSendWithZLT(u, EP_STREAM, (const u8 *)lsdr_stream_ptr(s_sent), len)
                : XUsbPs_EpBufferSend(u, EP_STREAM, (const u8 *)lsdr_stream_ptr(s_sent), len);
        if (r != XST_SUCCESS) {
            g_st.st_err++;
            break;
        }
        s_qlen[s_qt] = len;
        s_qdtd[s_qt] = (u8)((zlt && len >= EP_BULK_MPS && (len % EP_BULK_MPS) == 0) ? 2 : 1);
        s_qt = (s_qt + 1U) & 7U;
        s_qn++;
        s_sent += len;
    }
    g_st.st_sent = s_sent;
}

/* completamento di un dTD su EP2 (ISR) */
static void stream_tx_handler(void *ref, u8 ep, u8 ev, void *data)
{
    XUsbPs *u = (XUsbPs *)ref;
    (void)ep; (void)data;
    if (ev != XUSBPS_EP_EVENT_DATA_TX || s_qn == 0)
        return;
    if (--s_qdtd[s_qh] == 0) {
        s_done += s_qlen[s_qh];
        s_qh = (s_qh + 1U) & 7U;
        s_qn--;
        lsdr_stream_set_rp(s_done);
        g_st.st_done = s_done;
    }
    st_pump(u);
}

void lsdr_usb_poll(void)
{
    if (!g_running || !s_on)
        return;
    Xil_ExceptionDisableMask(XIL_EXCEPTION_IRQ);
    st_pump(&g_usb);
    Xil_ExceptionEnableMask(XIL_EXCEPTION_IRQ);
}

static void handle_request(XUsbPs *u, const u8 *rq, u32 len)
{
    u8  cmd, seq;
    u32 addr, cnt, i;

    if (len < LSDR_USB_HDR || (rq[0] | (rq[1] << 8)) != LSDR_USB_MAGIC) {
        send_rsp(u, 0, 0, LSDR_USB_ST_BADMAGIC, 0);
        return;
    }
    cmd  = rq[2];
    seq  = rq[3];
    addr = rd32le(&rq[4]);
    cnt  = rd32le(&rq[8]);
    g_st.last_cmd = cmd;

    switch (cmd) {
    case LSDR_USB_CMD_PING:                 /* eco del payload */
        if (cnt > len - LSDR_USB_HDR) { send_rsp(u, cmd, seq, LSDR_USB_ST_BADLEN, 0); break; }
        memcpy(&g_rsp[LSDR_USB_HDR], &rq[LSDR_USB_HDR], cnt);
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, cnt);
        break;

    case LSDR_USB_CMD_INFO:
        wr32le(&g_rsp[LSDR_USB_HDR +  0], LSDR_USB_INFO_MAGIC);
        wr32le(&g_rsp[LSDR_USB_HDR +  4], LSDR_USB_PROTO_VER);
        wr32le(&g_rsp[LSDR_USB_HDR +  8], LSDR_USB_MAX_RD_WORDS);
        wr32le(&g_rsp[LSDR_USB_HDR + 12], LSDR_USB_WINDOW);
        wr32le(&g_rsp[LSDR_USB_HDR + 16], LSDR_USB_MAX_WR_WORDS);
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, 20);
        break;

    case LSDR_USB_CMD_REG_READ:
    case LSDR_USB_CMD_REG_READ_FIXED:
        if ((addr & 3) || addr >= LSDR_USB_WINDOW) { send_rsp(u, cmd, seq, LSDR_USB_ST_BADADDR, 0); break; }
        if (cnt == 0 || cnt > LSDR_USB_MAX_RD_WORDS) { send_rsp(u, cmd, seq, LSDR_USB_ST_BADLEN, 0); break; }
        if (cmd == LSDR_USB_CMD_REG_READ && addr + cnt * 4 > LSDR_USB_WINDOW) {
            send_rsp(u, cmd, seq, LSDR_USB_ST_BADADDR, 0); break;
        }
        for (i = 0; i < cnt; i++) {
            u32 a = (cmd == LSDR_USB_CMD_REG_READ) ? addr + i * 4 : addr;
            wr32le(&g_rsp[LSDR_USB_HDR + i * 4], Xil_In32(LSDR_BASE + a));
        }
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, cnt * 4);
        break;

    case LSDR_USB_CMD_REG_WRITE:
    case LSDR_USB_CMD_REG_WRITE_FIXED:
        if ((addr & 3) || addr >= LSDR_USB_WINDOW) { send_rsp(u, cmd, seq, LSDR_USB_ST_BADADDR, 0); break; }
        if (cnt == 0 || cnt > LSDR_USB_MAX_WR_WORDS || LSDR_USB_HDR + cnt * 4 > len) {
            send_rsp(u, cmd, seq, LSDR_USB_ST_BADLEN, 0); break;
        }
        if (cmd == LSDR_USB_CMD_REG_WRITE && addr + cnt * 4 > LSDR_USB_WINDOW) {
            send_rsp(u, cmd, seq, LSDR_USB_ST_BADADDR, 0); break;
        }
        for (i = 0; i < cnt; i++) {
            u32 a = (cmd == LSDR_USB_CMD_REG_WRITE) ? addr + i * 4 : addr;
            Xil_Out32(LSDR_BASE + a, rd32le(&rq[LSDR_USB_HDR + i * 4]));
        }
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, 0);
        break;

    case LSDR_USB_CMD_STREAM_START: {
        lsdr_stream_cfg_t c;
        u32 ctrl, dec, src;
        if (cnt != 3 || LSDR_USB_HDR + 12U > len) { send_rsp(u, cmd, seq, LSDR_USB_ST_BADLEN, 0); break; }
        if (s_qn != 0) { send_rsp(u, cmd, seq, LSDR_USB_ST_BUSY, 0); break; }
        ctrl = rd32le(&rq[LSDR_USB_HDR]);
        dec  = rd32le(&rq[LSDR_USB_HDR + 4]);
        src  = rd32le(&rq[LSDR_USB_HDR + 8]);
        c.iq_on = (int)(ctrl & 1U);
        c.tr_on = (int)((ctrl >> 1) & 1U);
        c.fmt = (lsdr_iq_fmt_t)((ctrl >> 2) & 3U);
        c.shift = (int)((ctrl >> 4) & 0x1FU);
        c.log2w = (int)((ctrl >> 12) & 0xFU);
        c.tr_decim = dec;
        c.src = (int)src;
        s_on = 0;
        if (lsdr_stream_start(&c, 200U) != XST_SUCCESS) { send_rsp(u, cmd, seq, LSDR_USB_ST_FAIL, 0); break; }
        s_sent = s_done = 0;
        s_qh = s_qt = s_qn = 0;
        g_st.st_sent = g_st.st_done = 0;
        s_on = 1;
        g_st.st_on = 1;
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, 0);
        st_pump(u);
        break;
    }

    case LSDR_USB_CMD_STREAM_STOP:
        s_on = 0;
        g_st.st_on = 0;
        lsdr_stream_stop(100U);
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, 0);
        break;

    case LSDR_USB_CMD_STREAM_STATUS: {
        lsdr_stream_stat_t ps;
        lsdr_stream_stat(&ps);
        /* attivo, WP, byte in coda USB, byte trasmessi, trasferimenti in volo, pacchetti PL, persi I/Q,
           perse tracce, pacchetti I/Q, pacchetti traccia, stato PL, errori di invio su EP2 */
        wr32le(&g_rsp[LSDR_USB_HDR +  0], s_on);
        wr32le(&g_rsp[LSDR_USB_HDR +  4], ps.wp);
        wr32le(&g_rsp[LSDR_USB_HDR +  8], s_sent);
        wr32le(&g_rsp[LSDR_USB_HDR + 12], s_done);
        wr32le(&g_rsp[LSDR_USB_HDR + 16], s_qn);
        wr32le(&g_rsp[LSDR_USB_HDR + 20], ps.pkts);
        wr32le(&g_rsp[LSDR_USB_HDR + 24], ps.iq_drop);
        wr32le(&g_rsp[LSDR_USB_HDR + 28], ps.tr_drop);
        wr32le(&g_rsp[LSDR_USB_HDR + 32], ps.iq_pkts);
        wr32le(&g_rsp[LSDR_USB_HDR + 36], ps.tr_pkts);
        wr32le(&g_rsp[LSDR_USB_HDR + 40], ps.status);
        wr32le(&g_rsp[LSDR_USB_HDR + 44], g_st.st_err);
        send_rsp(u, cmd, seq, LSDR_USB_ST_OK, 48);
        break;
    }

    default:
        send_rsp(u, cmd, seq, LSDR_USB_ST_BADCMD, 0);
        break;
    }
}

static void bulk_handler(void *ref, u8 ep, u8 ev, void *data)
{
    XUsbPs *u = (XUsbPs *)ref;
    u8 *buf; u32 len, h;
    (void)data;

    if (ev != XUSBPS_EP_EVENT_DATA_RX) return;
    if (XUsbPs_EpBufferReceive(u, ep, &buf, &len, &h) != XST_SUCCESS) return;

    Xil_DCacheInvalidateRange((UINTPTR)buf, (len + 31u) & ~31u);
    g_st.rx_cnt++;
    g_st.rx_bytes += len;
    if (len > 0)
        handle_request(u, buf, len);
    XUsbPs_EpBufferRelease(h);
}

/* ingresso dell'interrupt USB: conta e registra lo stato prima del driver */
static void usb_isr(void *ref)
{
    u32 base = g_usb.Config.BaseAddress;
    u32 sts = XUsbPs_ReadReg(base, XUSBPS_ISR_OFFSET);
    u32 ss = XUsbPs_ReadReg(base, XUSBPS_EPSTAT_OFFSET);
    d_isr++;
    d_last_sts = sts;
    if (sts & XUSBPS_IXR_UI_MASK) d_ui++;
    if (ss & 1U) d_setup++;
    if (ss > d_max_setupstat) d_max_setupstat = ss;
    XUsbPs_IntrHandler(ref);
}

void lsdr_usb_debug(u32 *v)
{
    v[0] = d_isr; v[1] = d_ui; v[2] = d_setup; v[3] = d_gsd_fail; v[4] = d_last_sts; v[5] = d_max_setupstat;
    v[6] = (u32)(UINTPTR)g_dma;
    v[7] = g_running ? XUsbPs_ReadReg(g_usb.Config.BaseAddress, XUSBPS_EPLISTADDR_OFFSET) : 0U;
    v[8] = g_running ? XUsbPs_ReadReg(g_usb.Config.BaseAddress, XUSBPS_MODE_OFFSET) : 0U;
    v[9] = g_running ? XUsbPs_ReadReg(g_usb.Config.BaseAddress, XUSBPS_CMD_OFFSET) : 0U;
}

static void generic_handler(void *ref, u32 mask)
{
    (void)ref; (void)mask;
    g_st.irq_cnt++;
}

/* ------------------------------------------------------------------ */
/* Init                                                                */
/* ------------------------------------------------------------------ */
static int phy_reset(void)
{
    XGpioPs_Config *c = XGpioPs_LookupConfig(XPAR_XGPIOPS_0_DEVICE_ID);
    if (!c) return XST_FAILURE;
    if (XGpioPs_CfgInitialize(&g_gpio, c, c->BaseAddr) != XST_SUCCESS)
        return XST_FAILURE;
    XGpioPs_SetDirectionPin(&g_gpio, MIO_USB_RESETN, 1);
    XGpioPs_SetOutputEnablePin(&g_gpio, MIO_USB_RESETN, 1);
    XGpioPs_WritePin(&g_gpio, MIO_USB_RESETN, 0);
    usleep(5000);
    XGpioPs_WritePin(&g_gpio, MIO_USB_RESETN, 1);
    usleep(5000);
    return XST_SUCCESS;
}

/*
 * Il programma viene caricato via JTAG senza reset di sistema, dopo Linux/U-Boot della QSPI:
 * il distributore del GIC resta come lo ha lasciato Linux (piu' IRQ abilitati, senza handler
 * nostro) e XScuGic_CfgInitialize non lo reinizializza se lo trova gia' attivo. Appena gli IRQ
 * del core vengono smascherati quelle sorgenti generano una tempesta di interrupt. Si
 * disabilitano tutti gli IRQ periferici e privati, si azzerano i pendenti e si chiudono con EOI
 * quelli rimasti attivi (per esempio da un run precedente fermato dentro un handler).
 * ICDICER 0x180, ICDICPR 0x280, ICDABR 0x300; ICCEOIR 0x10. 96 ID sul Zynq-7000.
 */
static void gic_clean(u32 dist, u32 cpu)
{
    u32 n, b, act;

    for (n = 0; n < 3; n++) {
        Xil_Out32(dist + 0x180U + 4U * n, n ? 0xFFFFFFFFU : 0xFFFF0000U);  /* SGI sempre attivi */
        Xil_Out32(dist + 0x280U + 4U * n, n ? 0xFFFFFFFFU : 0xFFFF0000U);
        act = Xil_In32(dist + 0x300U + 4U * n);
        for (b = 0; b < 32; b++)
            if (act & (1U << b))
                Xil_Out32(cpu + 0x10U, 32U * n + b);
    }
}

static int irq_setup(void)
{
    XScuGic_Config *c = XScuGic_LookupConfig(XPAR_SCUGIC_SINGLE_DEVICE_ID);
    if (!c) return XST_FAILURE;
    if (XScuGic_CfgInitialize(&g_gic, c, c->CpuBaseAddress) != XST_SUCCESS)
        return XST_FAILURE;
    gic_clean(c->DistBaseAddress, c->CpuBaseAddress);
    Xil_ExceptionInit();
    Xil_ExceptionRegisterHandler(XIL_EXCEPTION_ID_IRQ_INT,
        (Xil_ExceptionHandler)XScuGic_InterruptHandler, &g_gic);
    if (XScuGic_Connect(&g_gic, XPAR_XUSBPS_0_INTR,
        (Xil_ExceptionHandler)usb_isr, &g_usb) != XST_SUCCESS)
        return XST_FAILURE;
    /* IRQ USB a livello alto, priorita' 0xA0 (esplicito: non si dipende dallo stato lasciato
       da chi ha usato il GIC prima di noi) */
    XScuGic_SetPriorityTriggerType(&g_gic, XPAR_XUSBPS_0_INTR, 0xA0, 0x1);
    return XST_SUCCESS;
}

/* da chiamare solo a configurazione completa: da qui gli interrupt USB arrivano all'handler */
static void irq_enable(void)
{
    XScuGic_Enable(&g_gic, XPAR_XUSBPS_0_INTR);
    Xil_ExceptionEnableMask(XIL_EXCEPTION_IRQ);
}

int lsdr_usb_init(void)
{
    XUsbPs_Config *cfg;
    XUsbPs_DeviceConfig dc;
    int st;

    if (g_running) return XST_SUCCESS;
    memset((void *)&g_st, 0, sizeof g_st);

    if (phy_reset() != XST_SUCCESS) return XST_FAILURE;

    cfg = XUsbPs_LookupConfig(XPAR_XUSBPS_0_DEVICE_ID);
    if (!cfg) return XST_FAILURE;
    st = XUsbPs_CfgInitialize(&g_usb, cfg, cfg->BaseAddress);
    if (st != XST_SUCCESS) return st;

    /* L'handler utente va registrato prima di ogni altra cosa: il driver, se trova un reset
       del bus senza handler, si ferma in un ciclo infinito (visto con il cavo collegato). */
    st = XUsbPs_IntrSetHandler(&g_usb, generic_handler, NULL, XUSBPS_IXR_UE_MASK);
    if (st != XST_SUCCESS) return st;

    if (irq_setup() != XST_SUCCESS) return XST_FAILURE;

    memset(&dc, 0, sizeof dc);
    dc.EpCfg[0].Out.Type = XUSBPS_EP_TYPE_CONTROL;
    dc.EpCfg[0].Out.NumBufs = 2;
    dc.EpCfg[0].Out.BufSize = 64;
    dc.EpCfg[0].Out.MaxPacketSize = 64;
    dc.EpCfg[0].In.Type = XUSBPS_EP_TYPE_CONTROL;
    dc.EpCfg[0].In.NumBufs = 2;
    dc.EpCfg[0].In.MaxPacketSize = 64;

    dc.EpCfg[1].Out.Type = XUSBPS_EP_TYPE_BULK;
    dc.EpCfg[1].Out.NumBufs = 16;
    dc.EpCfg[1].Out.BufSize = EP_BULK_MPS;
    dc.EpCfg[1].Out.MaxPacketSize = EP_BULK_MPS;
    dc.EpCfg[1].In.Type = XUSBPS_EP_TYPE_BULK;
    dc.EpCfg[1].In.NumBufs = 16;
    dc.EpCfg[1].In.MaxPacketSize = EP_BULK_MPS;
#if LSDR_USB_WITH_STREAM
    dc.EpCfg[2].Out.Type = XUSBPS_EP_TYPE_NONE;
    dc.EpCfg[2].In.Type = XUSBPS_EP_TYPE_BULK;
    dc.EpCfg[2].In.NumBufs = 16;
    dc.EpCfg[2].In.MaxPacketSize = EP_BULK_MPS;
    dc.NumEndpoints = 3;
#else
    dc.NumEndpoints = 2;
#endif

    memset(g_dma, 0, sizeof g_dma);
    Xil_DCacheFlushRange((UINTPTR)g_dma, sizeof g_dma);
    dc.DMAMemPhys = (u32)(UINTPTR)g_dma;

    st = XUsbPs_ConfigureDevice(&g_usb, &dc);
    if (st != XST_SUCCESS) return st;

    st = XUsbPs_EpSetHandler(&g_usb, 0, XUSBPS_EP_DIRECTION_OUT, ep0_handler, &g_usb);
    if (st != XST_SUCCESS) return st;
    st = XUsbPs_EpSetHandler(&g_usb, EP_BULK, XUSBPS_EP_DIRECTION_OUT, bulk_handler, &g_usb);
    if (st != XST_SUCCESS) return st;
#if LSDR_USB_WITH_STREAM
    st = XUsbPs_EpSetHandler(&g_usb, EP_STREAM, XUSBPS_EP_DIRECTION_IN, stream_tx_handler, &g_usb);
    if (st != XST_SUCCESS) return st;
#endif

    /* ConfigureDevice puo' lasciare il core gia' in RUN con interrupt abilitati: si ferma, si
       azzerano gli stati pendenti e si riparte solo ora, con tutto pronto (nuovo attach). */
    XUsbPs_Stop(&g_usb);
    XUsbPs_WriteReg(g_usb.Config.BaseAddress, XUSBPS_ISR_OFFSET, 0xFFFFFFFFU);
    XUsbPs_IntrEnable(&g_usb, XUSBPS_IXR_UR_MASK | XUSBPS_IXR_UI_MASK);
    irq_enable();
    XUsbPs_Start(&g_usb);
    g_running = 1;
    return XST_SUCCESS;
}

int lsdr_usb_running(void) { return g_running; }

void lsdr_usb_get_status(lsdr_usb_stat_t *o)
{
    u32 ps, spd;
    *o = *(const lsdr_usb_stat_t *)&g_st;
    if (!g_running) return;
    ps = XUsbPs_ReadReg(g_usb.Config.BaseAddress, XUSBPS_PORTSCR1_OFFSET);
    spd = (ps & XUSBPS_PORTSCR_PSPD_MASK) >> 26;
    o->portsc = ps;
    o->speed = (u8)spd;
    o->connected = (ps & XUSBPS_PORTSCR_CCS_MASK) ? 1 : 0;
    o->usbsts = XUsbPs_ReadReg(g_usb.Config.BaseAddress, XUSBPS_ISR_OFFSET);
}
