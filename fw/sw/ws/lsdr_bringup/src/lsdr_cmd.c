/*
 * lsdr_cmd.c - gestore dei comandi dal PC (vedi lsdr_cmd.h)
 */
#include <string.h>
#include "lsdr_cmd.h"
#include "lsdr_regs.h"
#include "lsdr_hw.h"
#include "lsdr_ad9363.h"
#include "lsdr_adif.h"
#include "lsdr_stream.h"
#include "lsdr_strnet.h"
#include "lsdr_txnet.h"
#include "lsdr_qspi.h"

#define FW_VER_NUM   0x0013U        /* 0.19: [15:8] major, [7:0] minor */

static lsdr_cmd_stats_t g_st;

/* ultima richiesta servita: per riconoscere le ritrasmissioni */
static uint8_t  g_last_req[LSDR_CMD_MAX_DGRAM];
static uint32_t g_last_req_len;
static uint32_t g_last_ip;
static uint16_t g_last_port;
static uint8_t  g_last_rsp[LSDR_CMD_MAX_DGRAM];
static uint32_t g_last_rsp_len;

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void wr32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint32_t hdr(uint8_t *rsp, uint8_t cmd, uint8_t seq, uint32_t status, uint32_t nbytes)
{
    rsp[0] = (uint8_t)LSDR_CMD_MAGIC;
    rsp[1] = (uint8_t)(LSDR_CMD_MAGIC >> 8);
    rsp[2] = cmd;
    rsp[3] = seq;
    wr32(rsp + 4, status);
    wr32(rsp + 8, nbytes);
    if (status != LSDR_CMD_ST_OK)
        g_st.errors++;
    return LSDR_CMD_HDR + nbytes;
}

/* esito di una funzione del driver: 0 = OK, altrimenti FAIL con il codice nel payload */
static uint32_t drv_result(uint8_t *rsp, uint8_t cmd, uint8_t seq, int ret)
{
    if (ret == 0)
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 0);
    wr32(rsp + LSDR_CMD_HDR, (uint32_t)ret);
    return hdr(rsp, cmd, seq, LSDR_CMD_ST_FAIL, 4);
}

static int pl_range_ok(uint32_t addr, uint32_t cnt, int fixed)
{
    if ((addr & 3U) || addr >= LSDR_CMD_WINDOW)
        return 0;
    return fixed || (uint64_t)addr + (uint64_t)cnt * 4U <= LSDR_CMD_WINDOW;
}

uint32_t lsdr_cmd_exec(const uint8_t *rq, uint32_t len, uint8_t *rsp, const net_peer_t *src)
{
    uint8_t cmd, seq;
    uint32_t addr, cnt, i, plen;
    const uint8_t *pl;
    int ret;

    if (len < LSDR_CMD_HDR || (rq[0] | (rq[1] << 8)) != LSDR_CMD_MAGIC)
        return hdr(rsp, 0, 0, LSDR_CMD_ST_BADMAGIC, 0);
    cmd  = rq[2];
    seq  = rq[3];
    addr = rd32(rq + 4);
    cnt  = rd32(rq + 8);
    pl   = rq + LSDR_CMD_HDR;
    plen = len - LSDR_CMD_HDR;
    g_st.requests++;
    g_st.last_cmd = cmd;

    switch (cmd) {
    case LSDR_CMD_PING:
        if (cnt > plen) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        memcpy(rsp + LSDR_CMD_HDR, pl, cnt);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, cnt);

    case LSDR_CMD_INFO: {
        uint32_t v = 0, b = 0;
        if (lsdr_rd(LSDR_REG_ID) == LSDR_ID_MAGIC) {
            v = lsdr_rd(LSDR_REG_VERSION);
            b = lsdr_rd(LSDR_REG_BUILD);
        }
        wr32(rsp + LSDR_CMD_HDR +  0, LSDR_CMD_INFO_MAGIC);
        wr32(rsp + LSDR_CMD_HDR +  4, LSDR_CMD_PROTO_VER);
        wr32(rsp + LSDR_CMD_HDR +  8, LSDR_CMD_MAX_RD_WORDS);
        wr32(rsp + LSDR_CMD_HDR + 12, LSDR_CMD_WINDOW);
        wr32(rsp + LSDR_CMD_HDR + 16, LSDR_CMD_MAX_WR_WORDS);
        wr32(rsp + LSDR_CMD_HDR + 20, FW_VER_NUM);
        wr32(rsp + LSDR_CMD_HDR + 24, v);
        wr32(rsp + LSDR_CMD_HDR + 28, b);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 32);
    }

    case LSDR_CMD_STATS: {
        const net_stats_t *n = net_get_stats();
        wr32(rsp + LSDR_CMD_HDR +  0, g_st.requests);
        wr32(rsp + LSDR_CMD_HDR +  4, g_st.duplicates);
        wr32(rsp + LSDR_CMD_HDR +  8, g_st.errors);
        wr32(rsp + LSDR_CMD_HDR + 12, n->rx_frames);
        wr32(rsp + LSDR_CMD_HDR + 16, n->rx_udp);
        wr32(rsp + LSDR_CMD_HDR + 20, n->tx_udp);
        wr32(rsp + LSDR_CMD_HDR + 24, n->tx_full);
        wr32(rsp + LSDR_CMD_HDR + 28, n->rx_icmp_echo);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 32);
    }

    case LSDR_CMD_MAP: {
        uint32_t n, off, kind, base = LSDR_CMD_HDR + 4U;
        if (lsdr_rd(LSDR_REG_ID) != LSDR_ID_MAGIC || lsdr_rd(LSDR_REG_VERSION) < 0x00000004U)
            return hdr(rsp, cmd, seq, LSDR_CMD_ST_NOTREADY, 0);
        n = lsdr_rd(LSDR_REG_DIR_COUNT);
        if (n > LSDR_CMD_MAP_MAX)
            n = LSDR_CMD_MAP_MAX;
        wr32(rsp + LSDR_CMD_HDR, n);
        for (i = 0; i < n; i++, base += 28U) {
            off  = lsdr_rd(LSDR_REG_DIR(i));
            kind = lsdr_rd(LSDR_REG_DIR(i) + 8U);
            wr32(rsp + base +  0, off);
            wr32(rsp + base +  4, lsdr_rd(LSDR_REG_DIR(i) + 4U));
            wr32(rsp + base +  8, kind);
            wr32(rsp + base + 12, lsdr_rd(LSDR_REG_DIR(i) + 12U));
            if ((kind & 0xFFU) == 1U && off < LSDR_CMD_WINDOW) {
                wr32(rsp + base + 16, lsdr_rd(off));
                wr32(rsp + base + 20, lsdr_rd(off + LSDR_PAGE_VERSION));
                wr32(rsp + base + 24, lsdr_rd(off + LSDR_PAGE_CAPS));
            } else {
                wr32(rsp + base + 16, 0);
                wr32(rsp + base + 20, 0);
                wr32(rsp + base + 24, 0);
            }
        }
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U + 28U * n);
    }

    case LSDR_CMD_REG_READ:
    case LSDR_CMD_REG_READ_FIXED: {
        int fixed = (cmd == LSDR_CMD_REG_READ_FIXED);
        if (cnt == 0 || cnt > LSDR_CMD_MAX_RD_WORDS) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (!pl_range_ok(addr, cnt, fixed))          return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADADDR, 0);
        for (i = 0; i < cnt; i++)
            wr32(rsp + LSDR_CMD_HDR + 4U * i, lsdr_rd(fixed ? addr : addr + 4U * i));
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U * cnt);
    }

    case LSDR_CMD_REG_WRITE:
    case LSDR_CMD_REG_WRITE_FIXED: {
        int fixed = (cmd == LSDR_CMD_REG_WRITE_FIXED);
        if (cnt == 0 || cnt > LSDR_CMD_MAX_WR_WORDS || 4U * cnt > plen)
            return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (!pl_range_ok(addr, cnt, fixed))
            return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADADDR, 0);
        for (i = 0; i < cnt; i++)
            lsdr_wr(fixed ? addr : addr + 4U * i, rd32(pl + 4U * i));
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 0);
    }

    case LSDR_CMD_STREAM_START: {
        lsdr_stream_cfg_t c;
        net_peer_t dst;
        uint32_t ctrl, port;
        if (plen < 16U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (src == NULL) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        strnet_stop();
        if (strnet_busy()) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BUSY, 0);
        ctrl = rd32(pl);
        c.iq_on = (int)(ctrl & 1U);
        c.tr_on = (int)((ctrl >> 1) & 1U);
        c.fmt = (lsdr_iq_fmt_t)((ctrl >> 2) & 3U);
        c.shift = (int)((ctrl >> 4) & 0x1FU);
        c.log2w = (int)((ctrl >> 12) & 0xFU);
        c.tr_decim = rd32(pl + 4);
        c.src = (int)rd32(pl + 8);
        port = rd32(pl + 12);
        if (port > 0xFFFFU) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        ret = lsdr_stream_start(&c, 200U);
        if (ret != 0) return drv_result(rsp, cmd, seq, ret);
        dst = *src;
        if (port) dst.port = (uint16_t)port;
        if (strnet_start(&dst) != 0) {
            lsdr_stream_stop(100U);
            return hdr(rsp, cmd, seq, LSDR_CMD_ST_BUSY, 0);
        }
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 0);
    }

    case LSDR_CMD_STREAM_STOP:
        strnet_stop();
        lsdr_stream_stop(100U);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 0);

    case LSDR_CMD_STREAM_STATUS: {
        lsdr_stream_stat_t ps;
        const strnet_stats_t *n = strnet_get_stats();
        uint32_t w[LSDR_CMD_STREAM_STATUS_WORDS];
        lsdr_stream_stat(&ps);
        w[0]  = (uint32_t)n->on;
        w[1]  = ps.wp;
        w[2]  = (uint32_t)n->sent;
        w[3]  = (uint32_t)n->acked;
        w[4]  = n->datagrams;
        w[5]  = n->inflight;
        w[6]  = ps.pkts;
        w[7]  = ps.iq_drop;
        w[8]  = ps.tr_drop;
        w[9]  = ps.iq_pkts;
        w[10] = ps.tr_pkts;
        w[11] = ps.status;
        w[12] = n->partial;
        w[13] = n->wrapped;
        w[14] = n->tx_full;
        w[15] = n->sync_err;
        for (i = 0; i < LSDR_CMD_STREAM_STATUS_WORDS; i++)
            wr32(rsp + LSDR_CMD_HDR + 4U * i, w[i]);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U * LSDR_CMD_STREAM_STATUS_WORDS);
    }

    case LSDR_CMD_TX_STATUS: {
        uint32_t w[TXNET_STATUS_WORDS];
        txnet_status(w);
        for (i = 0; i < TXNET_STATUS_WORDS; i++)
            wr32(rsp + LSDR_CMD_HDR + 4U * i, w[i]);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U * TXNET_STATUS_WORDS);
    }

    case LSDR_CMD_QSPI_INFO: {
        uint32_t w[3];
        ret = lsdr_qspi_info(w);
        if (ret) return drv_result(rsp, cmd, seq, ret);
        for (i = 0; i < 3U; i++)
            wr32(rsp + LSDR_CMD_HDR + 4U * i, w[i]);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 12U);
    }

    case LSDR_CMD_QSPI_ERASE:
        if (plen < 4U || rd32(pl) != QSPI_KEY_ERASE) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        return drv_result(rsp, cmd, seq, lsdr_qspi_erase(addr, cnt));

    case LSDR_CMD_QSPI_READ:
        if (cnt == 0 || cnt > QSPI_MAX_RW) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        ret = lsdr_qspi_read(addr, rsp + LSDR_CMD_HDR, cnt);
        if (ret) return drv_result(rsp, cmd, seq, ret);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, cnt);

    case LSDR_CMD_QSPI_WRITE:
        if (plen < 4U || rd32(pl) != QSPI_KEY_WRITE) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        if (cnt == 0 || cnt > QSPI_MAX_RW || plen < 4U + cnt) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        return drv_result(rsp, cmd, seq, lsdr_qspi_write(addr, pl + 4U, cnt));

    case LSDR_CMD_QSPI_CRC: {
        uint32_t crc = 0;
        ret = lsdr_qspi_crc(addr, cnt, &crc);
        if (ret) return drv_result(rsp, cmd, seq, ret);
        wr32(rsp + LSDR_CMD_HDR, crc);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U);
    }

    case LSDR_CMD_AD_INIT:
        if (addr > 1U || cnt > 1U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        return drv_result(rsp, cmd, seq, lsdr_ad9363_init((int)addr, (int)cnt));

    case LSDR_CMD_AD_RX_LO:
    case LSDR_CMD_AD_TX_LO: {
        uint64_t hz;
        if (plen < 8U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (!lsdr_ad9363_ready()) return hdr(rsp, cmd, seq, LSDR_CMD_ST_NOTREADY, 0);
        hz = (uint64_t)rd32(pl) | ((uint64_t)rd32(pl + 4) << 32);
        ret = (cmd == LSDR_CMD_AD_RX_LO) ? lsdr_ad9363_set_rx_lo(hz) : lsdr_ad9363_set_tx_lo(hz);
        return drv_result(rsp, cmd, seq, ret);
    }

    case LSDR_CMD_AD_RATE:
    case LSDR_CMD_AD_RX_BW:
    case LSDR_CMD_AD_TX_BW:
    case LSDR_CMD_AD_GC_MODE:
    case LSDR_CMD_AD_RX_GAIN:
    case LSDR_CMD_AD_TX_ATTEN: {
        uint32_t v;
        if (plen < 4U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (!lsdr_ad9363_ready()) return hdr(rsp, cmd, seq, LSDR_CMD_ST_NOTREADY, 0);
        if (cmd >= LSDR_CMD_AD_GC_MODE && addr > 1U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        v = rd32(pl);
        switch (cmd) {
        case LSDR_CMD_AD_RATE:     ret = lsdr_ad9363_set_rate(v); break;
        case LSDR_CMD_AD_RX_BW:    ret = lsdr_ad9363_set_rx_bw(v); break;
        case LSDR_CMD_AD_TX_BW:    ret = lsdr_ad9363_set_tx_bw(v); break;
        case LSDR_CMD_AD_GC_MODE:  ret = lsdr_ad9363_set_gc_mode((int)addr, (int)v); break;
        case LSDR_CMD_AD_RX_GAIN:  ret = lsdr_ad9363_set_rx_gain((int)addr, (int32_t)v); break;
        default:                   ret = lsdr_ad9363_set_tx_atten((int)addr, v); break;
        }
        return drv_result(rsp, cmd, seq, ret);
    }

    case LSDR_CMD_AD_STATUS: {
        lsdr_ad_status_t s;
        uint32_t w[LSDR_CMD_AD_STATUS_WORDS];
        memset(&s, 0, sizeof(s));
        if (lsdr_ad9363_ready() && (ret = lsdr_ad9363_status(&s)) != 0)
            return drv_result(rsp, cmd, seq, ret);
        w[0]  = (uint32_t)lsdr_ad9363_ready();
        w[1]  = (uint32_t)s.mode;
        w[2]  = (uint32_t)s.fdd;
        w[3]  = s.ensm;
        w[4]  = (uint32_t)s.rx_lo_hz;  w[5] = (uint32_t)(s.rx_lo_hz >> 32);
        w[6]  = (uint32_t)s.tx_lo_hz;  w[7] = (uint32_t)(s.tx_lo_hz >> 32);
        w[8]  = s.rx_fs_hz;
        w[9]  = s.tx_fs_hz;
        w[10] = s.rx_bw_hz;
        w[11] = s.tx_bw_hz;
        w[12] = s.gc_mode[0];
        w[13] = s.gc_mode[1];
        w[14] = (uint32_t)s.rx_gain_db[0];
        w[15] = (uint32_t)s.rx_gain_db[1];
        w[16] = s.tx_atten_mdb[0];
        w[17] = s.tx_atten_mdb[1];
        w[18] = (uint32_t)s.rssi_mdb[0];
        w[19] = (uint32_t)s.rssi_mdb[1];
        w[20] = (uint32_t)s.temp_mc;
        for (i = 0; i < LSDR_CMD_AD_STATUS_WORDS; i++)
            wr32(rsp + LSDR_CMD_HDR + 4U * i, w[i]);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4U * LSDR_CMD_AD_STATUS_WORDS);
    }

    case LSDR_CMD_AD_SPI_READ: {
        uint8_t v = 0;
        if (addr > 0x3FFU) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADADDR, 0);
        ret = lsdr_ad9363_ready() ? lsdr_ad9363_reg_read((uint16_t)addr, &v)
                                  : (ad9363_spi_read((uint16_t)addr, &v) == 0 ? 0 : -1);
        if (ret != 0) return drv_result(rsp, cmd, seq, ret);
        wr32(rsp + LSDR_CMD_HDR, v);
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_OK, 4);
    }

    case LSDR_CMD_AD_SPI_WRITE:
        if (addr > 0x3FFU) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADADDR, 0);
        if (plen < 4U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADLEN, 0);
        if (rd32(pl) > 0xFFU) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        ret = lsdr_ad9363_ready() ? lsdr_ad9363_reg_write((uint16_t)addr, (uint8_t)rd32(pl))
                                  : (ad9363_spi_write((uint16_t)addr, (uint8_t)rd32(pl)) == 0 ? 0 : -1);
        return drv_result(rsp, cmd, seq, ret);

    case LSDR_CMD_LVDS_TUNE:
        if (addr > 1U) return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADARG, 0);
        if (!lsdr_adif_probe()) return hdr(rsp, cmd, seq, LSDR_CMD_ST_FAIL, 0);
        if (!lsdr_ad9363_ready()) return hdr(rsp, cmd, seq, LSDR_CMD_ST_NOTREADY, 0);
        return drv_result(rsp, cmd, seq, addr ? lsdr_adif_tune_tx() : lsdr_adif_tune_rx());

    default:
        return hdr(rsp, cmd, seq, LSDR_CMD_ST_BADCMD, 0);
    }
}

/* ------------------------------------------------------------------------ */
/* server UDP                                                                */
/* ------------------------------------------------------------------------ */

static void cmd_udp_input(const net_peer_t *src, uint16_t dport, const uint8_t *data, uint16_t len)
{
    if (len > LSDR_CMD_MAX_DGRAM)
        return;
    g_st.last_ip = src->ip;
    if (g_last_rsp_len && src->ip == g_last_ip && src->port == g_last_port &&
        len == g_last_req_len && memcmp(data, g_last_req, len) == 0) {
        g_st.duplicates++;
        net_udp_send(src, dport, g_last_rsp, (uint16_t)g_last_rsp_len);
        return;
    }
    memcpy(g_last_req, data, len);
    g_last_req_len = len;
    g_last_ip = src->ip;
    g_last_port = src->port;
    g_last_rsp_len = lsdr_cmd_exec(data, len, g_last_rsp, src);
    net_udp_send(src, dport, g_last_rsp, (uint16_t)g_last_rsp_len);
}

void lsdr_cmd_start(void)
{
    memset(&g_st, 0, sizeof(g_st));
    g_last_rsp_len = 0;
    net_udp_bind(LSDR_CMD_PORT, cmd_udp_input);
}

const lsdr_cmd_stats_t *lsdr_cmd_get_stats(void) { return &g_st; }
