/*
 * main.c - LibreSDR bring-up bare-metal
 *
 * Verifica: blocco PL lsdr_base, XADC, bus I2C, frequenzimetro 40 MHz /
 * 10 MHz / PPS, DAC VCTCXO, PHY Ethernet, AD9363 (driver ADI no-OS).
 * Console UART0 115200 8N1, menu a comandi di un carattere.
 */
#include <stdio.h>
#include <string.h>
#include "xil_printf.h"
#include "xparameters.h"
#include "xuartps_hw.h"
#include "xtime_l.h"
#include "xstatus.h"
#include "sleep.h"

#include "lsdr_regs.h"
#include "lsdr_hw.h"
#include "board_i2c.h"
#include "board_ps.h"
#include "lsdr_ad9363.h"
#include "lsdr_adif.h"
#include "lsdr_dsp.h"
#include "lsdr_fft.h"
#include "lsdr_stream.h"
#include "lsdr_usb.h"
#include "lsdr_eth.h"
#include "lsdr_net.h"
#include "lsdr_cmd.h"
#include "lsdr_strnet.h"
#include "lsdr_noos_plat.h"
#include <malloc.h>

#define FW_NAME     "LibreSDR bring-up"
#define FW_VERSION  "0.16"

/* canale USB abbandonato (2026-11-09): codice lasciato nel progetto ma non avviato */
#define LSDR_WITH_USB   0

/* rete: indirizzi statici */
static const u8 g_eth_mac[6] = { 0x02, 0x4C, 0x53, 0x44, 0x52, 0x01 };
#define NET_IP      0xC0A83202U     /* 192.168.50.2 */
#define NET_MASK    0xFFFFFF00U     /* /24 */

#define AD9363_REG_SPI_CONF     0x000
#define AD9363_REG_PRODUCT_ID   0x037
#define AD9363_PRODUCT_MASK     0xF8
#define AD9363_PRODUCT_ID       0x08

#define RTL8211E_ID             0x001CC915U

#define FREQ_TIMEOUT_MS         3000U

/* Partitori 10k / 16k verso gli ingressi di U29 (schema rev5, foglio 2) */
static const char *const u29_rail[AD7291_NCH] = {
    "+3.3V", "+2.5V", "+1.8V", "+1.35V", "+1.0V", "+1.3V_A", "+1.3V_B", "+3.3V_CLK"
};
static const u32 u29_nom_mv[AD7291_NCH] = { 3300, 2500, 1800, 1350, 1000, 1300, 1300, 3300 };

/* ------------------------------------------------------------------------ */
/* Utilità console                                                           */
/* ------------------------------------------------------------------------ */

static int con_ready(void)
{
    return XUartPs_IsReceiveData(STDIN_BASEADDRESS);
}


/* servizio dei canali verso il PC: chiamato dal ciclo principale e durante l'attesa dei tasti */
static void bg_poll(void)
{
    lsdr_eth_poll();
    strnet_poll();
#if LSDR_WITH_USB
    lsdr_usb_poll();
#endif
}

/* attesa di un carattere: intanto la rete continua a ricevere servizio */
static char con_getc(void)
{
    while (!con_ready())
        bg_poll();
    return (char)inbyte();
}

static int con_readline(char *buf, int len)
{
    int n = 0;
    char c;

    for (;;) {
        c = con_getc();
        if (c == '\r' || c == '\n') {
            xil_printf("\r\n");
            buf[n] = '\0';
            return n;
        }
        if ((c == 0x08 || c == 0x7F) && n > 0) {
            n--;
            xil_printf("\b \b");
            continue;
        }
        if (c == 0x1B) {
            xil_printf("\r\n");
            buf[0] = '\0';
            return -1;
        }
        if (n < len - 1 && c >= 0x20 && c < 0x7F) {
            buf[n++] = c;
            outbyte(c);
        }
    }
}

static int parse_hex(const char *s, u32 *v)
{
    u32 r = 0;
    int digits = 0;

    while (*s == ' ') s++;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) s += 2;
    for (; *s; s++, digits++) {
        char c = *s;
        if (c >= '0' && c <= '9')      r = (r << 4) | (u32)(c - '0');
        else if (c >= 'a' && c <= 'f') r = (r << 4) | (u32)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') r = (r << 4) | (u32)(c - 'A' + 10);
        else if (c == ' ')             break;
        else                           return XST_FAILURE;
    }
    if (digits == 0)
        return XST_FAILURE;
    *v = r;
    return XST_SUCCESS;
}

static int parse_dec(const char *s, u32 *v)
{
    u32 r = 0;
    int digits = 0;

    while (*s == ' ') s++;
    for (; *s >= '0' && *s <= '9'; s++, digits++)
        r = r * 10U + (u32)(*s - '0');
    if (digits == 0 || (*s != '\0' && *s != ' '))
        return XST_FAILURE;
    *v = r;
    return XST_SUCCESS;
}

/* stampa un valore in milli-unità con 3 decimali, con segno */
static void print_milli(s32 v)
{
    u32 a = (u32)(v < 0 ? -v : v);
    xil_printf("%s%d.%03d", v < 0 ? "-" : "", a / 1000U, a % 1000U);
}

/* stampa una frequenza in Hz come MHz con 6 decimali */
static void print_mhz(u64 hz)
{
    xil_printf("%d.%06d MHz", (int)(hz / 1000000ULL), (int)(hz % 1000000ULL));
}

/*
 * Converte un numero decimale con al massimo 'dec' cifre dopo la virgola
 * (punto o virgola) in intero scalato di 10^dec. Es. "2400.5", dec=6 -> 2400500000.
 */
static int parse_fixed(const char *s, int dec, u64 *out, int *neg)
{
    u64 ip = 0, fp = 0;
    int nd = 0, digits = 0, i;

    while (*s == ' ') s++;
    *neg = 0;
    if (*s == '-') { *neg = 1; s++; }
    for (; *s >= '0' && *s <= '9'; s++, digits++)
        ip = ip * 10U + (u64)(*s - '0');
    if (*s == '.' || *s == ',') {
        s++;
        for (; *s >= '0' && *s <= '9'; s++, digits++) {
            if (nd < dec) { fp = fp * 10U + (u64)(*s - '0'); nd++; }
        }
    }
    if (digits == 0 || (*s != '\0' && *s != ' '))
        return XST_FAILURE;
    for (i = nd; i < dec; i++)
        fp *= 10U;
    for (i = 0; i < dec; i++)
        ip *= 10U;
    *out = ip + fp;
    return XST_SUCCESS;
}

static int ask_fixed(const char *prompt, int dec, u64 *v, int *neg)
{
    char buf[32];
    xil_printf("%s", prompt);
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_fixed(buf, dec, v, neg) != XST_SUCCESS) {
        xil_printf("annullato\r\n");
        return XST_FAILURE;
    }
    return XST_SUCCESS;
}

static int ask_channel(int *ch)
{
    char buf[8];
    xil_printf("canale (1/2): ");
    if (con_readline(buf, sizeof(buf)) <= 0 || (buf[0] != '1' && buf[0] != '2') || buf[1]) {
        xil_printf("annullato\r\n");
        return XST_FAILURE;
    }
    *ch = buf[0] - '1';
    return XST_SUCCESS;
}

static void print_result(int ret)
{
    if (ret == 0) xil_printf("ok\r\n");
    else          xil_printf("errore %d\r\n", ret);
}

static const char *ok_str(int ok)
{
    return ok ? "OK  " : "FAIL";
}

/* ------------------------------------------------------------------------ */
/* Test                                                                      */
/* ------------------------------------------------------------------------ */

/* mappa dei blocchi del PL (lsdr_base >= 0.4): una riga per voce */
static void print_pl_map(void)
{
    u32 n = lsdr_rd(LSDR_REG_DIR_COUNT), k, off, size, kind, tag;
    char t[5];

    if (n > 16U) n = 16U;
    xil_printf("       mappa del PL: %d blocchi\r\n", (int)n);
    for (k = 0; k < n; k++) {
        off  = lsdr_rd(LSDR_REG_DIR(k));
        size = lsdr_rd(LSDR_REG_DIR(k) + 4U);
        kind = lsdr_rd(LSDR_REG_DIR(k) + 8U) & 0xFFU;
        tag  = lsdr_rd(LSDR_REG_DIR(k) + 12U);
        t[0] = (char)(tag >> 24); t[1] = (char)(tag >> 16); t[2] = (char)(tag >> 8); t[3] = (char)tag; t[4] = 0;
        if (kind == 1U)
            xil_printf("         0x%05x %s registri  v%d  caps 0x%08x\r\n", (unsigned)off, t,
                       (int)lsdr_rd(off + LSDR_PAGE_VERSION), (unsigned)lsdr_rd(off + LSDR_PAGE_CAPS));
        else
            xil_printf("         0x%05x %s memoria   %d KB\r\n", (unsigned)off, t, (int)(size >> 10));
    }
}

static int test_pl(void)
{
    u32 ver = 0, build = 0;
    int ok = (lsdr_hw_probe(&ver, &build) == XST_SUCCESS);

    xil_printf("[%s] PL lsdr_base", ok_str(ok));
    if (ok)
        xil_printf(": v%d.%d, build %06d-%04d (aammgg-hhmm)",
                   (int)(ver >> 16), (int)(ver & 0xFFFFU),
                   (int)(build / 10000U), (int)(build % 10000U));
    else
        xil_printf(": ID letto 0x%08x (atteso 0x%08x)", lsdr_rd(LSDR_REG_ID), LSDR_ID_MAGIC);
    xil_printf("\r\n");
    if (ok && ver >= 0x00000004U)
        print_pl_map();
    return ok;
}

static int test_xadc(void)
{
    xadc_meas_t m;
    int ok = (xadc_read(&m) == XST_SUCCESS);

    xil_printf("[%s] XADC: Tdie ", ok_str(ok));
    print_milli(m.temp_mc);
    xil_printf(" C | VCCINT %d  VCCAUX %d  VCCBRAM %d  VCCPINT %d  VCCPAUX %d  VCCO_DDR %d mV\r\n",
               m.vccint_mv, m.vccaux_mv, m.vccbram_mv,
               m.vccpint_mv, m.vccpaux_mv, m.vccoddr_mv);
    return ok;
}

static int cmd_i2c_scan(u8 *found, int max)
{
    int n = i2c_scan(found, max);
    int i;

    xil_printf("[%s] I2C EXP: %d dispositivi:", ok_str(n > 0), n);
    for (i = 0; i < n; i++) {
        const char *what = "";
        if (found[i] >= 0x20 && found[i] <= 0x2F) what = " (AD7291?)";
        else if (found[i] >= 0x50 && found[i] <= 0x57) what = " (EEPROM?)";
        xil_printf(" 0x%02x%s", found[i], what);
    }
    xil_printf("\r\n");
    return n;
}

static int cmd_ad7291_all(void)
{
    u8 found[16];
    int n = i2c_scan(found, 16);
    int i, ch, cnt = 0;

    for (i = 0; i < n; i++) {
        u8 a = found[i];
        s32 t;

        if (a < 0x20 || a > 0x2F)
            continue;
        cnt++;
        if (ad7291_init(a) != XST_SUCCESS) {
            xil_printf("[FAIL] AD7291 @0x%02x: init fallito\r\n", a);
            continue;
        }
        xil_printf("AD7291 @0x%02x", a);
        if (ad7291_read_temp(a, &t) == XST_SUCCESS) {
            xil_printf("  T = ");
            print_milli(t);
            xil_printf(" C");
        }
        xil_printf("\r\n");
        xil_printf("  ch  pin[mV]  rail[mV]  (scala 26/16, nominali U29)\r\n");
        for (ch = 0; ch < AD7291_NCH; ch++) {
            u32 mv;
            if (ad7291_read_mv(a, ch, &mv) != XST_SUCCESS) {
                xil_printf("  %d   errore lettura\r\n", ch);
                continue;
            }
            xil_printf("  %d   %4d     %5d     %-10s nom %d\r\n",
                       ch, mv, (mv * 26U) / 16U, u29_rail[ch], u29_nom_mv[ch]);
        }
    }
    if (cnt == 0)
        xil_printf("[FAIL] nessun AD7291 trovato (0x20..0x2F)\r\n");
    return cnt;
}

static void print_freq(const lsdr_freq_t *f)
{
    s32 ppb;

    /* gate = 100e6 cicli FCLK0 (1 s rispetto al quarzo PS 50 MHz) */
    xil_printf("  40 MHz VCTCXO  (rif. quarzo PS): %d Hz", f->cnt40);
    ppb = ((s32)f->cnt40 - 40000000) * 25;
    xil_printf("  (");
    print_milli(ppb);
    xil_printf(" ppm)\r\n");

    if (f->cnt10 > 9000000U && f->cnt10 < 11000000U) {
        s64 diff = (s64)f->cnt40 * 10000000LL - (s64)f->cnt10 * 40000000LL;
        xil_printf("  10 MHz esterno (rif. quarzo PS): %d Hz\r\n", f->cnt10);
        ppb = (s32)((diff * 25LL) / (s64)f->cnt10);
        xil_printf("  40 MHz VCTCXO  (rif. 10 MHz)   : ");
        print_milli(ppb);
        xil_printf(" ppm\r\n");
    } else {
        xil_printf("  10 MHz esterno: assente (%d conteggi)\r\n", f->cnt10);
    }

    if (f->pps_valid) {
        ppb = ((s32)f->pps_period - 40000000) * 25;
        xil_printf("  PPS: %d impulsi, periodo %d cicli 40 MHz -> VCTCXO ",
                   f->pps_count, f->pps_period);
        print_milli(ppb);
        xil_printf(" ppm\r\n");
    } else {
        xil_printf("  PPS: assente (%d impulsi totali)\r\n", f->pps_count);
    }
}

static int test_freq(void)
{
    lsdr_freq_t f;
    int ok;

    xil_printf("       misura frequenze (2 s)...\r\n");
    if (lsdr_freq_measure(&f, FREQ_TIMEOUT_MS) != XST_SUCCESS) {
        xil_printf("[FAIL] frequenzimetro: nessun gate concluso\r\n");
        return 0;
    }
    /* 40 MHz entro +-100 ppm rispetto al quarzo PS */
    ok = (f.cnt40 > 39996000U && f.cnt40 < 40004000U);
    xil_printf("[%s] clock 40 MHz verso FPGA\r\n", ok_str(ok));
    print_freq(&f);
    return ok;
}

static int ad9363_identify(u8 *id)
{
    lsdr_ad_reset();
    if (ad9363_spi_write(AD9363_REG_SPI_CONF, 0x81) != XST_SUCCESS) return XST_FAILURE;
    if (ad9363_spi_write(AD9363_REG_SPI_CONF, 0x00) != XST_SUCCESS) return XST_FAILURE;
    usleep(100);
    return ad9363_spi_read(AD9363_REG_PRODUCT_ID, id);
}

static int test_ad9363(void)
{
    u8 id = 0;
    int ok;

    /* con il driver attivo non si resetta il chip: sola lettura dell'ID */
    if (lsdr_ad9363_ready())
        ok = (lsdr_ad9363_reg_read(AD9363_REG_PRODUCT_ID, &id) == 0);
    else
        ok = (ad9363_identify(&id) == XST_SUCCESS);
    ok = ok && ((id & AD9363_PRODUCT_MASK) == AD9363_PRODUCT_ID);

    xil_printf("[%s] AD9363 SPI: reg 0x037 = 0x%02x (product 0x%02x, rev %d), CTRL_OUT = 0x%02x\r\n",
               ok_str(ok), id, id & AD9363_PRODUCT_MASK, id & 0x07U, lsdr_ad_ctrl_out());
    return ok;
}

static int test_phy(void)
{
    u32 addr = 0, id = 0;
    u16 bmsr = 0;
    int ok;

    if (phy_find(&addr, &id) != XST_SUCCESS) {
        xil_printf("[FAIL] PHY Ethernet: nessuna risposta MDIO\r\n");
        return 0;
    }
    mdio_read(addr, 1, &bmsr);
    mdio_read(addr, 1, &bmsr);      /* il bit di link è latched: seconda lettura */
    ok = ((id & 0xFFFFFFF0U) == (RTL8211E_ID & 0xFFFFFFF0U));
    xil_printf("[%s] PHY Ethernet: addr %d, ID 0x%08x%s, link %s\r\n",
               ok_str(ok), addr, id, ok ? " (RTL8211E)" : "",
               (bmsr & 0x0004U) ? "UP" : "down (subito dopo l'avvio: autonegoziazione in corso, ~3 s)");
    return ok;
}

static int test_adif(void);

static void run_selftest(void)
{
    u8 found[16];
    int pass = 0, total = 0;

    xil_printf("\r\n==== Self-test ====\r\n");
    total++; pass += test_pl();
    total++; pass += test_xadc();
    total++; pass += (cmd_i2c_scan(found, 16) > 0);
    total++; pass += (cmd_ad7291_all() > 0);
    total++; pass += test_freq();
    total++; pass += test_ad9363();
    total++; pass += test_adif();
    total++; pass += test_phy();
    xil_printf("==== %d/%d superati ====\r\n\r\n", pass, total);
}

/* ------------------------------------------------------------------------ */
/* Comandi                                                                   */
/* ------------------------------------------------------------------------ */

/* ------------------------------------------------------------------------ */
/* AD9363 tramite driver no-OS                                               */
/* ------------------------------------------------------------------------ */

static const char *const gc_name[] = { "manuale", "AGC veloce", "AGC lento", "AGC ibrido" };
static const char *const ensm_name[] = { "TX", "RX", "ALERT", "FDD", "WAIT", "SLEEP", "PINCTRL", "PINCTRL_FDD" };

static void cmd_ad_status(void)
{
    lsdr_ad_status_t st;
    int ch;

    if (lsdr_ad9363_status(&st) != 0) {
        xil_printf("AD9363 non inizializzato (comando 'I')\r\n");
        return;
    }
    xil_printf("AD9363  modo %s, %s, ENSM %s, Tdie ",
               st.mode == LSDR_AD_MODE_EXTENDED ? "ESTESO (70-6000 MHz, fuori spec)" : "AD9363 (325-3800 MHz)",
               st.fdd ? "FDD (TX+RX)" : "solo RX",
               st.ensm < 8 ? ensm_name[st.ensm] : "?");
    print_milli(st.temp_mc);
    xil_printf(" C\r\n  RX LO ");
    print_mhz(st.rx_lo_hz);
    xil_printf("   TX LO ");
    print_mhz(st.tx_lo_hz);
    xil_printf("\r\n  Fs RX ");
    print_mhz(st.rx_fs_hz);
    xil_printf("   Fs TX ");
    print_mhz(st.tx_fs_hz);
    xil_printf("\r\n  BW RX ");
    print_mhz(st.rx_bw_hz);
    xil_printf("   BW TX ");
    print_mhz(st.tx_bw_hz);
    xil_printf("\r\n");
    for (ch = 0; ch < st.nch; ch++) {
        xil_printf("  CH%d  RX: %s, guadagno %d dB, RSSI ", ch + 1,
                   st.gc_mode[ch] < 4 ? gc_name[st.gc_mode[ch]] : "?", (int)st.rx_gain_db[ch]);
        print_milli(st.rssi_mdb[ch]);
        xil_printf(" dB   TX: attenuazione ");
        print_milli((s32)st.tx_atten_mdb[ch]);
        xil_printf(" dB\r\n");
    }
}

static void cmd_ad_init(void)
{
    char buf[8];
    int mode, fdd = 1, n, ret;

    xil_printf("modo: 0 = AD9363 (325-3800 MHz, BW 20 MHz)  1 = esteso (70-6000 MHz, BW 56 MHz, fuori spec): ");
    if (con_readline(buf, sizeof(buf)) <= 0 || (buf[0] != '0' && buf[0] != '1') || buf[1]) {
        xil_printf("annullato\r\n");
        return;
    }
    mode = buf[0] - '0';
    xil_printf("duplex: 0 = solo RX, TX spento (scalda meno)  1 = FDD, TX+RX (predefinito): ");
    n = con_readline(buf, sizeof(buf));
    if (n < 0 || (n > 0 && ((buf[0] != '0' && buf[0] != '1') || buf[1]))) {
        xil_printf("annullato\r\n");
        return;
    }
    if (n > 0)
        fdd = buf[0] - '0';
    xil_printf("inizializzazione AD9363 (calibrazioni, qualche secondo)...\r\n");
    ret = lsdr_ad9363_init(mode, fdd);
    if (ret != 0) {
        xil_printf("ERRORE inizializzazione: %d\r\n", ret);
        return;
    }
    cmd_ad_status();
}

/*
 * Prova del percorso di errore dell'inizializzazione. Con N > 0 fa fallire la transazione
 * SPI numero N. Con N = 0 esegue una scansione su molti punti (ogni init fallita deve
 * liberare tutta la memoria e non bloccare il firmware). Alcuni guasti non fanno fallire
 * l'init: il driver ritenta le letture di polling.
 */
static int fault_run(u32 n, struct mallinfo *after)
{
    int ret;

    lsdr_spi_count = 0;
    lsdr_spi_fail_at = n;
    ret = lsdr_ad9363_init(LSDR_AD_MODE_AD9363, 0);
    lsdr_spi_fail_at = 0;
    *after = mallinfo();
    return ret;
}

static void cmd_fault_test(void)
{
    char buf[16];
    u32 n;
    struct mallinfo a, b;
    int ret;

    xil_printf("transazione SPI da far fallire (1..1300), 0 = scansione automatica: ");
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &n) != XST_SUCCESS) {
        xil_printf("annullato\r\n");
        return;
    }

    if (n != 0) {
        a = mallinfo();
        ret = fault_run(n, &b);
        xil_printf("init -> %d  (transazioni SPI eseguite: %d)\r\n", ret, (int)lsdr_spi_count);
        xil_printf("memoria in uso: prima %d, dopo %d byte\r\n", a.uordblks, b.uordblks);
        xil_printf("%s\r\n", ret == 0 ? "l'init e' riuscita nonostante il guasto (lettura ritentata)"
                                       : "percorso di errore superato, AD9363 NON inizializzato: usare 'I'");
        return;
    }

    {
        u32 k, base, nfail = 0, nok = 0, nleak = 0;

        /* riferimento: init fallita subito = nessuna istanza del driver viva */
        fault_run(1U, &b);
        base = (u32)b.uordblks;
        xil_printf("riferimento memoria senza driver: %d byte\r\n", base);

        for (k = 5; k <= 1300; k += 37) {
            ret = fault_run(k, &b);
            if (ret != 0) {
                nfail++;
                if ((u32)b.uordblks != base) {
                    nleak++;
                    xil_printf("  N=%d: init fallita, ma memoria %d (differenza %d)\r\n",
                               k, b.uordblks, (int)((u32)b.uordblks - base));
                }
            } else {
                nok++;
            }
        }
        xil_printf("scansione finita: %d init fallite, %d riuscite, perdite in %d casi\r\n",
                   nfail, nok, nleak);
        xil_printf("%s\r\n", nleak == 0 ? "ESITO: OK, nessuna perdita e nessun blocco"
                                          : "ESITO: PERDITE RILEVATE");
        xil_printf("AD9363 NON inizializzato: usare 'I' per ripristinarlo\r\n");
    }
}

static void cmd_ad_lo(int tx)
{
    u64 hz;
    int neg;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_fixed(tx ? "TX LO [MHz]: " : "RX LO [MHz]: ", 6, &hz, &neg) != XST_SUCCESS || neg)
        return;
    print_result(tx ? lsdr_ad9363_set_tx_lo(hz) : lsdr_ad9363_set_rx_lo(hz));
}

static void cmd_ad_rate(void)
{
    u64 hz;
    int neg;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_fixed("sample rate RX/TX [MSPS] (2.084 .. 61.44): ", 6, &hz, &neg) != XST_SUCCESS || neg)
        return;
    print_result(lsdr_ad9363_set_rate((u32)hz));
}

static void cmd_ad_bw(int tx)
{
    u64 hz;
    int neg;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_fixed(tx ? "banda RF TX [MHz]: " : "banda RF RX [MHz]: ", 6, &hz, &neg) != XST_SUCCESS || neg)
        return;
    print_result(tx ? lsdr_ad9363_set_tx_bw((u32)hz) : lsdr_ad9363_set_rx_bw((u32)hz));
}

static void cmd_ad_gain(void)
{
    u64 v;
    int neg, ch;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_channel(&ch) != XST_SUCCESS) return;
    if (ask_fixed("guadagno RX [dB] (modo manuale): ", 0, &v, &neg) != XST_SUCCESS) return;
    print_result(lsdr_ad9363_set_rx_gain(ch, neg ? -(s32)v : (s32)v));
}

static void cmd_ad_gc(void)
{
    u64 v;
    int neg, ch;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_channel(&ch) != XST_SUCCESS) return;
    if (ask_fixed("modo guadagno (0 manuale, 1 AGC veloce, 2 AGC lento, 3 ibrido): ", 0, &v, &neg) != XST_SUCCESS || neg)
        return;
    print_result(lsdr_ad9363_set_gc_mode(ch, (int)v));
}

static void cmd_ad_atten(void)
{
    u64 mdb;
    int neg, ch;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (ask_channel(&ch) != XST_SUCCESS) return;
    if (ask_fixed("attenuazione TX [dB] (0 .. 89.75, passo 0.25): ", 3, &mdb, &neg) != XST_SUCCESS || neg)
        return;
    print_result(lsdr_ad9363_set_tx_atten(ch, (u32)mdb));
}


/* ------------------------------------------------------------------------ */
/* Interfaccia dati LVDS (ADIF)                                              */
/* ------------------------------------------------------------------------ */

static const char *const txsrc_name[8] = { "zero", "tono", "PRBS", "loopback RX", "DUC (pagina TX)", "?", "?", "?" };

static int test_adif(void)
{
    lsdr_adif_status_t st;
    int ok = lsdr_adif_probe();

    xil_printf("[%s] ADIF: ID %08X\r\n", ok_str(ok), lsdr_rd(LSDR_ADIF_BASE + ADIF_REG_ID));
    if (ok) {
        lsdr_adif_status(&st);
        xil_printf("       DATA_CLK %d kHz\r\n", st.dclk_khz);
    }
    return ok;
}

static void cmd_adif_status(void)
{
    lsdr_adif_status_t st;

    if (!lsdr_adif_probe()) { xil_printf("blocco ADIF non presente\r\n"); return; }
    lsdr_adif_status(&st);
    xil_printf("DATA_CLK         : %d kHz %s\r\n", st.dclk_khz, (st.status & ADIF_ST_DCLK) ? "" : "(assente)");
    xil_printf("campioni ricevuti: %s\r\n", (st.status & ADIF_ST_SAMPLES) ? "si" : "no");
    xil_printf("errore frame     : %s\r\n", (st.status & ADIF_ST_FRAME_ERR) ? "SI" : "no");
    xil_printf("errori PRBS CH1  : %s (%d)\r\n", (st.status & ADIF_ST_PN1_ERR) ? "SI" : "no", st.pn1_cnt);
    xil_printf("errori PRBS CH2  : %s (%d)\r\n", (st.status & ADIF_ST_PN2_ERR) ? "SI" : "no", st.pn2_cnt);
    xil_printf("modo             : %s, sorgente TX: %s\r\n",
               (st.ctrl & 1U) ? "1R1T" : "2R2T", txsrc_name[(st.ctrl >> 4) & 7U]);
    lsdr_adif_clear();
    xil_printf("(flag e contatori azzerati)\r\n");
}

static void cmd_tune(int tx)
{
    int ret;

    if (!lsdr_adif_probe()) { xil_printf("blocco ADIF non presente\r\n"); return; }
    ret = tx ? lsdr_adif_tune_tx() : lsdr_adif_tune_rx();
    print_result(ret);
}

static void cmd_tx_src(void)
{
    char buf[8];
    lsdr_ad_status_t st;
    u64 v;
    int neg, src;

    if (!lsdr_adif_probe()) { xil_printf("blocco ADIF non presente\r\n"); return; }
    xil_printf("sorgente TX: 0 zero  1 tono  2 PRBS  3 loopback RX  4 DUC: ");
    if (con_readline(buf, sizeof(buf)) <= 0 || buf[0] < '0' || buf[0] > '4' || buf[1]) {
        xil_printf("annullato\r\n");
        return;
    }
    src = buf[0] - '0';
    if (src == ADIF_TX_TONE) {
        u32 amp;
        if (!lsdr_ad9363_ready() || lsdr_ad9363_status(&st) != 0) {
            xil_printf("AD9363 non inizializzato (comando 'I'): serve la frequenza di campionamento\r\n");
            return;
        }
        if (ask_fixed("frequenza tono [kHz] (negativa ammessa): ", 3, &v, &neg) != XST_SUCCESS)
            return;
        lsdr_adif_set_tone(neg ? -(s32)v : (s32)v, st.tx_fs_hz, 1500U);
        amp = 1500U;
        xil_printf("ampiezza %d/2047 (fs = %d Hz)\r\n", amp, st.tx_fs_hz);
    }
    lsdr_adif_set_tx_src(src);
    xil_printf("sorgente TX: %s\r\n", txsrc_name[src]);
}

static u32 isqrt64(u64 x)
{
    u64 r = 0, bit = 1ULL << 62;
    while (bit > x) bit >>= 2;
    while (bit) {
        if (x >= r + bit) { x -= r + bit; r = (r >> 1) + bit; }
        else r >>= 1;
        bit >>= 2;
    }
    return (u32)r;
}

/* DFT diretta a 256 punti (rotazione ricorsiva: niente libm) sul canale 1 */
#define DFT_N 256
static void dft_peak(const s16 *xi, const s16 *xq, u32 fs_hz)
{
    static const double c1 = 0.99969881869620422, s1 = 0.02454122852291229; /* 2*pi/256 */
    double best = -1.0;
    int kbest = 0, k, n;

    for (k = 0; k < DFT_N; k++) {
        double wr = 1.0, wi = 0.0, cr = 1.0, ci = 0.0, re = 0.0, im = 0.0;
        /* passo di rotazione per il bin k: (c1 + j s1)^k */
        for (n = 0; n < k; n++) {
            double t = cr * c1 - ci * s1;
            ci = cr * s1 + ci * c1;
            cr = t;
        }
        wr = 1.0; wi = 0.0;
        for (n = 0; n < DFT_N; n++) {
            /* e^{-j 2 pi k n / N} = wr - j wi ; x = xi + j xq */
            re += xi[n] * wr + xq[n] * wi;
            im += xq[n] * wr - xi[n] * wi;
            {
                double t = wr * cr - wi * ci;
                wi = wr * ci + wi * cr;
                wr = t;
            }
        }
        {
            double p = re * re + im * im;
            if (p > best) { best = p; kbest = k; }
        }
    }
    {
        int kk = (kbest >= DFT_N / 2) ? kbest - DFT_N : kbest;
        s64 f = ((s64)kk * (s64)fs_hz) / DFT_N;
        xil_printf("picco spettrale: bin %d, %d Hz (risoluzione %d Hz)\r\n", kk, (s32)f, fs_hz / DFT_N);
    }
}


static void cmd_loopback(void)
{
    char buf[8];
    int ret;

    if (!lsdr_ad9363_ready()) { xil_printf("AD9363 non inizializzato (comando 'I')\r\n"); return; }
    if (!lsdr_ad9363_is_fdd()) { xil_printf("serve il modo FDD: comando 'I', duplex 1\r\n"); return; }
    xil_printf("loopback digitale TX -> RX nel chip: 0 = spento  1 = acceso: ");
    if (con_readline(buf, sizeof(buf)) <= 0 || (buf[0] != '0' && buf[0] != '1') || buf[1]) {
        xil_printf("annullato\r\n");
        return;
    }
    if (buf[0] == '1')
        lsdr_ad9363_set_ensm(LSDR_ENSM_FDD);
    ret = lsdr_ad9363_bist_loopback(buf[0] == '1');
    print_result(ret);
}

static void cmd_capture(int dump)
{
    static s16 ci[DFT_N], cq[DFT_N];
    lsdr_iq_t s;
    lsdr_ad_status_t st;
    u32 n = DFT_N, i;
    s64 si = 0, sq = 0;
    u64 pw = 0;
    s32 pk = 0;
    int ret;

    if (!lsdr_adif_probe()) { xil_printf("blocco ADIF non presente\r\n"); return; }
    ret = lsdr_adif_capture(n, 100U);
    if (ret != XST_SUCCESS) {
        xil_printf("cattura fallita (%d): %s\r\n", ret,
                   ret == XST_DEVICE_BLOCK_NOT_FOUND ? "DATA_CLK assente (AD9363 inizializzato?)" : "timeout");
        return;
    }
    for (i = 0; i < n; i++) {
        lsdr_adif_cap_read(i, &s);
        ci[i] = (s16)s.i1; cq[i] = (s16)s.q1;
        si += s.i1; sq += s.q1;
        pw += (u64)((s64)s.i1 * s.i1 + (s64)s.q1 * s.q1);
        if (s.i1 > pk)  pk = s.i1;
        if (-s.i1 > pk) pk = -s.i1;
        if (s.q1 > pk)  pk = s.q1;
        if (-s.q1 > pk) pk = -s.q1;
        if (dump && i < 32)
            xil_printf("%3d  I1=%5d Q1=%5d   I2=%5d Q2=%5d\r\n", i, s.i1, s.q1, s.i2, s.q2);
    }
    xil_printf("campioni: %d  CH1: DC I=%d Q=%d  RMS=%d LSB  picco=%d (fondo scala 2047)\r\n",
               n, (s32)(si / (s64)n), (s32)(sq / (s64)n), isqrt64(pw / n), pk);
    if (lsdr_ad9363_ready() && lsdr_ad9363_status(&st) == 0)
        dft_peak(ci, cq, st.rx_fs_hz);
}

#if LSDR_WITH_USB
static void cmd_usb(void)
{
    lsdr_usb_stat_t st;
    static const char *spd[4] = { "FS", "LS", "HS", "?" };

    if (!lsdr_usb_running()) {
        int r = lsdr_usb_init();
        if (r != XST_SUCCESS) {
            xil_printf("USB: init fallita (%d)\r\n", r);
            return;
        }
        xil_printf("USB: avviato (VID %04x PID %04x). Collega il cavo a USB-C #2.\r\n",
                   LSDR_USB_VID, LSDR_USB_PID);
    }
    lsdr_usb_get_status(&st);
    xil_printf("USB: %s, velocita %s, config %d, ultima req std 0x%02x\r\n",
               st.connected ? "connesso" : "scollegato",
               spd[st.speed & 3], st.config, st.last_req);
    xil_printf("     setup %u, irq %u, bulk rx %u (%u B), tx %u, err %u, ultimo cmd 0x%02x, PORTSC 0x%08x\r\n",
               st.setup_cnt, st.irq_cnt, st.rx_cnt, st.rx_bytes, st.tx_cnt, st.err_cnt, st.last_cmd, st.portsc);
    xil_printf("     streaming EP2: %s, byte in coda %u, trasmessi %u, errori di invio %u\r\n",
               st.st_on ? "attivo" : "fermo", st.st_sent, st.st_done, st.st_err);
    {
        u32 d[10];
        lsdr_usb_debug(d);
        xil_printf("     diag: isr %u, ui %u, setupstat %u, getsetup falliti %u, ultimo USBSTS 0x%x, max SETUPSTAT 0x%x\r\n"
                   "           g_dma 0x%08x, EPLISTADDR 0x%08x, MODE 0x%x, CMD 0x%x\r\n",
                   d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7], d[8], d[9]);
    }
}
#endif

/* ------------------------------------------------------------------------ */
/* Ethernet: avvio e sotto-menu 'E'                                          */
/* ------------------------------------------------------------------------ */

static void print_ip(u32 ip)
{
    xil_printf("%d.%d.%d.%d", (ip >> 24) & 0xFFU, (ip >> 16) & 0xFFU, (ip >> 8) & 0xFFU, ip & 0xFFU);
}

static void print_mac(const u8 *m)
{
    xil_printf("%02x:%02x:%02x:%02x:%02x:%02x", m[0], m[1], m[2], m[3], m[4], m[5]);
}

static int eth_tx_send(u8 *buf, u32 len) { return lsdr_eth_tx_send(buf, len); }

/* streaming su UDP: accesso al PL e al GEM per lsdr_strnet */
static u32 sn_rd_wp(void)       { return lsdr_stream_wp(); }
static void sn_wr_rp(u32 rp)    { lsdr_stream_set_rp(rp); }
static u32 sn_rd32(u32 pos)     { return Xil_In32(LSDR_STR_RING_ADDR + (pos & (lsdr_stream_ring_size() - 1U))); }
static u32 sn_now_us(void)
{
    XTime t;
    XTime_GetTime(&t);
    return (u32)(t / (COUNTS_PER_SECOND / 1000000U));
}
static int sn_tx(u8 *h, u32 hl, const u32 *a, const u32 *l, u32 n, u32 cookie)
{
    return lsdr_eth_tx_sg_send(h, hl, a, l, n, strnet_tx_done, cookie) == XST_SUCCESS ? 0 : -1;
}

static void eth_link_changed(int up)
{
    lsdr_eth_link_t l;
    lsdr_eth_get_link(&l);
    if (up) {
        xil_printf("\r\n[ETH] link UP %d Mb/s %s duplex\r\n", l.speed, l.fdx ? "full" : "half");
        net_announce();
    } else {
        xil_printf("\r\n[ETH] link down\r\n");
    }
}

static int eth_start(void)
{
    int r = lsdr_eth_init(g_eth_mac);
    if (r != XST_SUCCESS)
        return r;
    net_init(g_eth_mac, NET_IP, NET_MASK, lsdr_eth_tx_alloc, eth_tx_send);
    lsdr_cmd_start();                       /* comandi dal PC su UDP 50000 */
    {
        strnet_io_t io;
        io.ring_addr = LSDR_STR_RING_ADDR;
        io.ring_size = lsdr_stream_ring_size();
        io.rd_wp = sn_rd_wp;
        io.wr_rp = sn_wr_rp;
        io.rd32 = sn_rd32;
        io.tx_alloc = lsdr_eth_tx_sg_alloc;
        io.tx_send = sn_tx;
        io.now_us = sn_now_us;
        strnet_init(&io);
    }
    lsdr_eth_set_rx_cb(net_input);
    lsdr_eth_set_link_cb(eth_link_changed);
    return XST_SUCCESS;
}

static void eth_print_status(void)
{
    lsdr_eth_link_t l;
    lsdr_eth_stats_t e;
    const net_stats_t *n = net_get_stats();
    const net_arp_entry_t *a = net_arp_table();
    u16 r[8] = { 0 };
    u16 dly = 0;
    u32 i;

    if (!lsdr_eth_ready()) {
        xil_printf("Ethernet non inizializzata ('i' per riprovare)\r\n");
        return;
    }
    lsdr_eth_get_link(&l);
    lsdr_eth_get_stats(&e);
    xil_printf("link: ");
    if (l.up) xil_printf("UP %d Mb/s %s duplex", l.speed, l.fdx ? "full" : "half");
    else      xil_printf("down");
    xil_printf("   cambi di stato %u\r\n", l.link_changes);
    xil_printf("MAC "); print_mac(g_eth_mac);
    xil_printf("   IP "); print_ip(net_ip());
    xil_printf("   mask "); print_ip(net_mask());
    xil_printf("\r\n");

    lsdr_eth_phy_read(0x00, &r[0]); lsdr_eth_phy_read(0x01, &r[1]); lsdr_eth_phy_read(0x01, &r[1]);
    lsdr_eth_phy_read(0x05, &r[2]); lsdr_eth_phy_read(0x0A, &r[3]); lsdr_eth_phy_read(0x11, &r[4]);
    lsdr_eth_phy_read(0x18, &r[5]);
    lsdr_eth_rgmii_get(&dly);
    xil_printf("PHY addr %d ID 0x%08x: BMCR %04x BMSR %04x ANLPAR %04x 1000SR %04x PHYSR %04x RXERC %04x\r\n",
               l.phy_addr, l.phy_id, r[0], r[1], r[2], r[3], r[4], r[5]);
    xil_printf("    ritardi RGMII (pag. 0xA4 reg 0x1C) = %04x: forzati %s, bit12 %d, bit11 %d\r\n",
               dly, (dly & 0x2000U) ? "si" : "no (pin di strap)", (dly >> 12) & 1U, (dly >> 11) & 1U);

    xil_printf("GEM  TX: in coda %u, ok %u, errori %u, coda piena %u, underrun %u\r\n",
               e.tx_frames, e.hw_tx_ok, e.tx_err, e.tx_full, e.hw_tx_urun);
    xil_printf("     RX: ok %u, allo stack %u, FCS %u, simboli %u, allineamento %u, lunghezza %u,\r\n"
               "         corti %u, lunghi %u, risorse %u, overrun %u, BNA %u, desc errati %u\r\n",
               e.hw_rx_ok, e.rx_frames, e.hw_rx_fcs, e.hw_rx_sym, e.hw_rx_align, e.hw_rx_len,
               e.hw_rx_under, e.hw_rx_over, e.hw_rx_res, e.hw_rx_ovr + e.rx_ovr, e.rx_bna, e.rx_bad_desc);
    xil_printf("NET  frame %u (non per noi %u, malformati %u)  ARP: richieste %u risposte %u inviati %u\r\n",
               n->rx_frames, n->rx_not_ours, n->rx_bad, n->rx_arp_req, n->rx_arp_rep, n->tx_arp);
    xil_printf("     IP %u (checksum %u, frammenti %u, altri protocolli %u)  ping ricevuti %u risposti %u\r\n",
               n->rx_ip, n->rx_ip_csum, n->rx_ip_frag, n->rx_ip_other, n->rx_icmp_echo, n->tx_icmp_echo);
    xil_printf("     UDP ricevuti %u (checksum %u, porta chiusa %u) inviati %u  coda TX piena %u\r\n",
               n->rx_udp, n->rx_udp_csum, n->rx_udp_noport, n->tx_udp, n->tx_full);
    {
        const lsdr_cmd_stats_t *c = lsdr_cmd_get_stats();
        xil_printf("CMD  UDP %d: richieste %u, ritrasmissioni servite %u, errori %u, ultimo comando 0x%02x da ",
                   LSDR_CMD_PORT, c->requests, c->duplicates, c->errors, c->last_cmd);
        print_ip(c->last_ip);
        xil_printf("\r\n");
    }
    {
        const strnet_stats_t *t = strnet_get_stats();
        xil_printf("STR  UDP: %s verso ", t->on ? "attivo" : "fermo");
        print_ip(t->dst.ip);
        xil_printf(":%d, inviati %u kB (confermati %u kB) in %u datagrammi (corti %u, a cavallo %u),\r\n"
                   "     in volo %u, coda piena %u, intestazioni PL non valide %u\r\n",
                   t->dst.port, (u32)(t->sent >> 10), (u32)(t->acked >> 10), t->datagrams, t->partial, t->wrapped,
                   t->inflight, t->tx_full, t->sync_err);
    }
    for (i = 0; i < NET_ARP_N; i++) {
        if (!a[i].age) continue;
        xil_printf("     ARP: "); print_ip(a[i].ip); xil_printf(" -> "); print_mac(a[i].mac); xil_printf("\r\n");
    }
}

static void cmd_eth(void)
{
    char buf[16];
    u32 v;
    int quit = 0;

    xil_printf("Ethernet. Comandi: s stato  a ARP gratuito  r riavvia autonegoziazione\r\n"
               "  d ritardi RGMII  i reinizializza GEM  z azzera contatori  q esci\r\n");
    while (!quit) {
        xil_printf("ETH> ");
        switch (con_getc()) {
        case 's': xil_printf("\r\n"); eth_print_status(); break;
        case 'a': xil_printf("\r\n"); net_announce(); xil_printf("ARP gratuito inviato\r\n"); break;
        case 'r': xil_printf("\r\n"); lsdr_eth_restart_an(); xil_printf("autonegoziazione riavviata\r\n"); break;
        case 'd':
            xil_printf("\r\nritardi RGMII: 0 = dai pin di strap (default)  1 = forzati, nessuno\r\n"
                       "  2 = forzato bit 11  3 = forzato bit 12  4 = forzati entrambi: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v > 4) { xil_printf("annullato\r\n"); break; }
            {
                static const u16 code[5] = { 0x0000U, 0x2000U, 0x2800U, 0x3000U, 0x3800U };
                u16 rb = 0;
                lsdr_eth_rgmii_set(code[v]);
                lsdr_eth_rgmii_get(&rb);
                xil_printf("registro 0x1C = %04x, autonegoziazione riavviata (link giu' per ~3 s)\r\n", rb);
            }
            break;
        case 'i': xil_printf("\r\nreinizializzazione: "); print_result(eth_start()); break;
        case 'z': xil_printf("\r\n"); lsdr_eth_clear_stats(); net_clear_stats(); xil_printf("contatori azzerati\r\n"); break;
        case 'q': case 'Q': xil_printf("\r\n"); quit = 1; break;
        case '\r': case '\n': xil_printf("\r\n"); break;
        default: xil_printf("\r\n?\r\n"); break;
        }
    }
}

/* ------------------------------------------------------------------------ */
/* Catena DSP (PL): sotto-menu 'D'                                           */
/* ------------------------------------------------------------------------ */

static lsdr_dsp_cfg_t g_dsp;
static int g_dsp_init;
static int g_dsp_g;                 /* guadagno digitale 2^g del CIC */
static int g_dsp_fir;               /* 0 passante, 1 compensazione */

static const char *const dsp_src_name[DSP_SRC_COUNT] = {
    "nessuna", "RX CH1 grezzo (x2048)", "RX CH2 grezzo (x2048)", "uscita mixer", "uscita CIC",
    "uscita FIR", "uscita finale"
};

static int dsp_fs(u32 *fs)
{
    lsdr_ad_status_t st;
    if (!lsdr_ad9363_ready() || lsdr_ad9363_status(&st) != 0) {
        xil_printf("AD9363 non inizializzato (comando 'I'): serve la frequenza di campionamento\r\n");
        return XST_FAILURE;
    }
    *fs = st.rx_fs_hz;
    return XST_SUCCESS;
}

static void dsp_print_cfg(const lsdr_dsp_cfg_t *c, u32 fs)
{
    u32 rate = fs ? fs / c->r / (c->hb ? 2U : 1U) : 0U;
    int k;

    xil_printf("  catena %s, canale CH%d, semibanda %s\r\n",
               c->en ? "ATTIVA" : "ferma", c->ch + 1, c->hb ? "si (/2)" : "no");
    xil_printf("  NCO: inc 0x%08x", c->nco_inc);
    if (fs) xil_printf("  = %d Hz", lsdr_dsp_nco_hz(c->nco_inc, fs));
    xil_printf("\r\n  CIC: R=%d  shift=%d  C=0x%05x  (guadagno 2^%d)\r\n", c->r, c->sh, c->c, g_dsp_g);
    if (fs) xil_printf("  fs ingresso %d Hz -> uscita %d Hz\r\n", fs, rate);
    xil_printf("  FIR (Q2.16):");
    for (k = 0; k < DSP_NTAPS; k++) xil_printf(" %d", c->coef[k]);
    xil_printf("\r\n");
}

static void dsp_status_line(void)
{
    u32 s = lsdr_dsp_status();
    xil_printf("  stato 0x%02x: %s%s  saturazioni: CIC %s  FIR %s  HB %s\r\n", s,
               (s & DSP_ST_RUN) ? "in funzione" : "ferma",
               (s & DSP_ST_APPLY_BUSY) ? ", APPLY in corso" : "",
               (s & DSP_ST_OVF_CIC) ? "SI" : "no",
               (s & DSP_ST_OVF_FIR) ? "SI" : "no",
               (s & DSP_ST_OVF_HB) ? "SI" : "no");
}

static void dsp_set_cic(u32 r, int g)
{
    u32 sh, c;
    int ret = lsdr_dsp_cic_params(r, g, &sh, &c);
    if (ret != XST_SUCCESS) {
        xil_printf("parametri non validi: R 1..%d, guadagno 2^g con g <= log2(R^5)\r\n", DSP_R_MAX);
        return;
    }
    g_dsp.r = r; g_dsp.sh = sh; g_dsp.c = c; g_dsp_g = g;
    xil_printf("R=%d  g=%d  -> shift %d, C 0x%05x (ricordare 'a' per applicare)\r\n", r, g, sh, c);
}

static void dsp_capture_cmd(void)
{
    char buf[16];
    u32 n = 1024, src = DSP_SRC_OUT, i;
    s64 si = 0, sq = 0, pw = 0;
    s32 pk = 0, x, y;
    int ret;

    xil_printf("sorgente: 1 RX CH1  2 RX CH2  3 mixer  4 CIC  5 FIR  6 finale [6]: ");
    if (con_readline(buf, sizeof(buf)) > 0 && parse_dec(buf, &src) != XST_SUCCESS) { xil_printf("annullato\r\n"); return; }
    if (src < 1 || src >= DSP_SRC_COUNT) { xil_printf("annullato\r\n"); return; }
    xil_printf("campioni 1..%d [1024]: ", DSP_CAP_MAX);
    if (con_readline(buf, sizeof(buf)) > 0 && parse_dec(buf, &n) != XST_SUCCESS) { xil_printf("annullato\r\n"); return; }
    ret = lsdr_dsp_capture((int)src, n, 200U);
    if (ret != XST_SUCCESS) {
        xil_printf("cattura fallita (%d): %s\r\n", ret,
                   ret == XST_DEVICE_BLOCK_NOT_FOUND ? "DATA_CLK assente" :
                   ret == XST_INVALID_PARAM ? "parametri" : "timeout (catena ferma? serve 'e' + 'a')");
        return;
    }
    for (i = 0; i < n; i++) {
        lsdr_dsp_cap_read(i, &x, &y);
        si += x; sq += y;
        pw += (s64)x * x + (s64)y * y;
        if (x > pk) pk = x;
        if (-x > pk) pk = -x;
        if (y > pk) pk = y;
        if (-y > pk) pk = -y;
        if (i < 16) xil_printf("%4d  I=%9d  Q=%9d\r\n", i, x, y);
    }
    {
        s64 mi = si / (s64)n, mq = sq / (s64)n;
        s64 ac = pw / (s64)n - (mi * mi + mq * mq);
        if (ac < 0) ac = 0;
        xil_printf("%s, %d campioni: DC I=%d Q=%d  |DC|=%d  RMS AC=%d  picco=%d (fondo scala 8388607)\r\n",
                   dsp_src_name[src], n, (s32)mi, (s32)mq, isqrt64((u64)(mi * mi + mq * mq)), isqrt64((u64)ac), pk);
    }
    dsp_status_line();
}

/* preset di prova: il tono TX (comandi 'I', 'L' 1, 'y' 1) viene portato in continua dal mixer */
static void dsp_preset(void)
{
    u64 v;
    int neg, ret;
    u32 fs;

    if (dsp_fs(&fs) != XST_SUCCESS) return;
    if (ask_fixed("frequenza del tono TX [kHz]: ", 3, &v, &neg) != XST_SUCCESS) return;
    g_dsp.en = 1; g_dsp.hb = 1;
    g_dsp.nco_inc = lsdr_dsp_nco_inc((neg ? -(s64)v : (s64)v) * 1000LL, fs);
    g_dsp.nco_poff = 0;
    dsp_set_cic(4U, 0);
    memcpy(g_dsp.coef, lsdr_dsp_coef_comp, sizeof(g_dsp.coef));
    g_dsp_fir = 1;
    ret = lsdr_dsp_apply(&g_dsp, 100U);
    if (ret != XST_SUCCESS) { xil_printf("APPLY fallita (%d)\r\n", ret); return; }
    dsp_print_cfg(&g_dsp, fs);
    xil_printf("applicato. Ora 'c' (finale): |DC| ~ ampiezza del tono nella banda in uscita.\r\n");
}

static void cmd_dsp(void)
{
    char buf[40];
    u32 fs = 0;
    int quit = 0, ret;
    u64 v;
    int neg;

    if (!lsdr_dsp_probe()) { xil_printf("blocco DSP non presente (bitstream senza catena DSP?)\r\n"); return; }
    if (!lsdr_dsp_router_probe()) { xil_printf("bitstream DSP v1 senza router: serve il bitstream aggiornato\r\n"); return; }
    if (!g_dsp_init) {
        lsdr_dsp_read_cfg(&g_dsp);
        g_dsp_init = 1;
    }
    if (!lsdr_ad9363_ready() || dsp_fs(&fs) != XST_SUCCESS) fs = 0;
    xil_printf("DSP (v%d). Comandi: s stato  n NCO  r decimazione+guadagno  f FIR  h semibanda  k canale\r\n"
               "  e on/off  a APPLY (azzera anche le saturazioni)  c cattura  t preset prova col tono TX  q esci\r\n",
               lsdr_rd(LSDR_DSP_BASE + DSP_REG_VERSION));
    while (!quit) {
        xil_printf("DSP> ");
        switch (con_getc()) {
        case 's':
            xil_printf("\r\nconfigurazione in attesa di APPLY:\r\n");
            dsp_print_cfg(&g_dsp, fs);
            dsp_status_line();
            break;
        case 'n':
            if (fs == 0 && dsp_fs(&fs) != XST_SUCCESS) break;
            if (ask_fixed("\r\nfrequenza NCO [Hz] (negativa ammessa, 3 decimali): ", 3, &v, &neg) != XST_SUCCESS) break;
            g_dsp.nco_inc = lsdr_dsp_nco_inc(neg ? -(s64)v : (s64)v, fs);
            xil_printf("inc 0x%08x = %d Hz\r\n", g_dsp.nco_inc, lsdr_dsp_nco_hz(g_dsp.nco_inc, fs));
            break;
        case 'r': {
            u32 r, g = 0;
            xil_printf("\r\nR (1..%d): ", DSP_R_MAX);
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &r) != XST_SUCCESS) { xil_printf("annullato\r\n"); break; }
            xil_printf("guadagno digitale 2^g, g (0 = unitario) [0]: ");
            if (con_readline(buf, sizeof(buf)) > 0 && parse_dec(buf, &g) != XST_SUCCESS) { xil_printf("annullato\r\n"); break; }
            dsp_set_cic(r, (int)g);
            break;
        }
        case 'f':
            xil_printf("\r\nFIR: 0 passante  1 compensazione CIC (15 tap, banda 0..0,2 fs_out): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || (buf[0] != '0' && buf[0] != '1') || buf[1]) { xil_printf("annullato\r\n"); break; }
            memcpy(g_dsp.coef, buf[0] == '1' ? lsdr_dsp_coef_comp : lsdr_dsp_coef_pass, sizeof(g_dsp.coef));
            g_dsp_fir = buf[0] - '0';
            xil_printf("FIR: %s\r\n", g_dsp_fir ? "compensazione" : "passante");
            break;
        case 'h':
            g_dsp.hb ^= 1;
            xil_printf("\r\nsemibanda %s\r\n", g_dsp.hb ? "si" : "no");
            break;
        case 'k':
            xil_printf("\r\n");
            { int chn; if (ask_channel(&chn) == XST_SUCCESS) { g_dsp.ch = chn; xil_printf("canale CH%d\r\n", g_dsp.ch + 1); } }
            break;
        case 'e':
            g_dsp.en ^= 1;
            xil_printf("\r\ncatena %s dopo APPLY\r\n", g_dsp.en ? "attiva" : "ferma");
            break;
        case 'a':
            ret = lsdr_dsp_apply(&g_dsp, 100U);
            if (ret == XST_DEVICE_BLOCK_NOT_FOUND) xil_printf("\r\nDATA_CLK assente (comando 'I')\r\n");
            else { xil_printf("\r\nAPPLY: "); print_result(ret); dsp_status_line(); }
            break;
        case 'c': xil_printf("\r\n"); dsp_capture_cmd(); break;
        case 't': xil_printf("\r\n"); dsp_preset(); break;
        case 'q': case 'Q': xil_printf("\r\n"); quit = 1; break;
        case '\r': case '\n': xil_printf("\r\n"); break;
        default: xil_printf("\r\n?\r\n"); break;
        }
    }
}

/* ------------------------------------------------------------------------ */
/* FFT (PL): sotto-menu 'S'                                                  */
/* ------------------------------------------------------------------------ */

static lsdr_fft_cfg_t g_fft = { 10, 0, 0, 0, 4, DSP_SRC_OUT, LSDR_WIN_BH4, 8.6, 1.0, 1.0, LSDR_TR_LIVE, 1, 0 };
static int32_t g_bi[8192], g_bq[8192];
static double  g_pw[8192], g_tmp[8192];
static u32     g_fft_last, g_tr_last;
static uint16_t g_tr[8192];

/* stampa x con 1 decimale (xil_printf non ha %f) */
static void print_d1(double x)
{
    long long v = (long long)(x * 10.0 + (x >= 0 ? 0.5 : -0.5));
    long long a = v < 0 ? -v : v;
    xil_printf("%s%d.%d", v < 0 ? "-" : "", (int)(a / 10), (int)(a % 10));
}

/* frequenza di campionamento della sorgente scelta (0 se non nota) */
static u32 fft_src_fs(int src)
{
    lsdr_ad_status_t st;
    u32 fs, r, ctrl;
    if (!lsdr_ad9363_ready() || lsdr_ad9363_status(&st) != 0) return 0;
    fs = st.rx_fs_hz;
    r = (lsdr_rd(LSDR_DSP_BASE + DSP_REG_CIC_RM1) & 0x1FFFU) + 1U;
    ctrl = lsdr_rd(LSDR_DSP_BASE + DSP_REG_CTRL);
    switch (src) {
    case DSP_SRC_CIC: case DSP_SRC_FIR: return fs / r;
    case DSP_SRC_OUT: return fs / r / ((ctrl & DSP_CTRL_HB) ? 2U : 1U);
    default: return fs;
    }
}

/* bin (ordine naturale) della posizione di lettura p */
static u32 fft_bin_of(u32 p) { return g_fft.shift_view ? (p ^ (1U << (g_fft.log2n - 1))) : p; }

static s32 fft_bin_hz(u32 k, u32 fs)
{
    u32 n = 1U << g_fft.log2n;
    s64 kk = (k < n / 2) ? (s64)k : (s64)k - (s64)n;
    return (s32)((kk * (s64)fs) / (s64)n);
}

/* k-esimo elemento (0-based) di a[0..n-1] (quickselect, modifica a) */
static double qselect(double *a, int n, int k)
{
    int lo = 0, hi = n - 1;
    while (lo < hi) {
        double p = a[(lo + hi) / 2];
        int i = lo, j = hi;
        while (i <= j) {
            while (a[i] < p) i++;
            while (a[j] > p) j--;
            if (i <= j) { double t = a[i]; a[i] = a[j]; a[j] = t; i++; j--; }
        }
        if (k <= j) hi = j; else if (k >= i) lo = i; else return a[k];
    }
    return a[k];
}

/* picchi (massimi locali) e rumore mediano di g_pw[0..n-1] */
static void fft_report(u32 n, u32 f, u32 fs, const char *what)
{
    u32 k;
    int t, top[5];
    double med;

    for (k = 0; k < n; k++) g_tmp[k] = g_pw[k];
    med = qselect(g_tmp, (int)n, (int)n / 2);
    for (t = 0; t < 5; t++) top[t] = -1;
    for (k = 0; k < n; k++) {
        double p = g_pw[k];
        double l = g_pw[(k + n - 1) % n], r = g_pw[(k + 1) % n];
        if (p < l || p < r) continue;              /* solo massimi locali */
        for (t = 0; t < 5; t++) {
            if (top[t] < 0 || p > g_pw[top[t]]) {
                int u;
                for (u = 4; u > t; u--) top[u] = top[u - 1];
                top[t] = (int)k;
                break;
            }
        }
    }
    xil_printf("%sblocco %d, N=%d, %s, fs sorgente %d Hz, RBW ", what, f, n, lsdr_win_name[g_fft.win], fs);
    print_d1((double)fs / (double)n * g_fft.enbw);
    xil_printf(" Hz%s\r\n", (lsdr_fft_status() & FFT_ST_SAT) ? "  SATURAZIONE: aumentare la scala 'o'" : "");
    xil_printf("  rumore (mediana dei bin): "); print_d1(med); xil_printf(" dBFS/bin\r\n");
    for (t = 0; t < 5 && top[t] >= 0; t++) {
        u32 b = fft_bin_of((u32)top[t]);
        xil_printf("  picco %d: pos %4d bin %4d  %9d Hz  ", t + 1, top[t], b, fft_bin_hz(b, fs));
        print_d1(g_pw[top[t]]);
        xil_printf(" dBFS\r\n");
    }
}

static void fft_show(int dump)
{
    u32 n = 1U << g_fft.log2n, k, f, fs = fft_src_fs(g_fft.src);
    int ret;

    ret = lsdr_fft_read(&g_fft, g_fft_last, g_bi, g_bq, n, &f, 2000U);
    if (ret != XST_SUCCESS) {
        xil_printf("nessun blocco nuovo (FFT ferma o sorgente senza campioni? 'a' per applicare)\r\n");
        return;
    }
    g_fft_last = lsdr_fft_frames();
    for (k = 0; k < n; k++)
        g_pw[k] = lsdr_fft_dbfs(&g_fft, g_bi[k], g_bq[k]);
    fft_report(n, f, fs, "");
    if (dump) {
        for (k = 0; k < n && k < 32U; k++) {
            xil_printf("%4d bin %4d  I=%11d Q=%11d  ", k, fft_bin_of(k), g_bi[k], g_bq[k]);
            print_d1(g_pw[k]);
            xil_printf(" dBFS\r\n");
        }
    }
}

/* traccia: lettura (dB calcolati nel PL), picchi e rumore */
static void tr_show(void)
{
    u32 n = 1U << g_fft.log2n, k, f, fs = fft_src_fs(g_fft.src), st;
    char what[80];

    if (lsdr_fft_tr_read(&g_fft, g_tr_last, g_tr, n, &f, 3000U) != XST_SUCCESS) {
        xil_printf("nessuna traccia nuova (FFT ferma? 'a' per applicare)\r\n");
        return;
    }
    g_tr_last = lsdr_fft_tr_frames();
    st = lsdr_fft_tr_status();
    for (k = 0; k < n; k++)
        g_pw[k] = lsdr_fft_tr_dbfs(&g_fft, g_tr[k]);
    snprintf(what, sizeof(what), "traccia %s, n=%u%s, ", lsdr_tr_name[g_fft.tr_mode], (unsigned)(st & 0xFFFFU),
             (st & FFT_TR_ST_DONE) ? " (misura completa)" : "");
    fft_report(n, f, fs, what);
}

static void tr_print_cfg(void)
{
    u32 fs = fft_src_fs(g_fft.src), st = lsdr_fft_tr_status();
    xil_printf("  traccia %s, K=%d%s", lsdr_tr_name[g_fft.tr_mode], g_fft.tr_k ? g_fft.tr_k : 1U,
               g_fft.tr_stop ? ", stop a K" : "");
    if (fs && (g_fft.tr_mode == LSDR_TR_PAVG || g_fft.tr_mode == LSDR_TR_LAVG)) {
        xil_printf(", blocchi/s ");
        print_d1((double)fs / (double)(1U << g_fft.log2n));
        xil_printf(", VBW ~ ");
        print_d1(lsdr_fft_k_to_vbw((double)fs, g_fft.log2n, g_fft.tr_k));
        xil_printf(" Hz");
    }
    xil_printf("\r\n  stato traccia: n=%d%s, tracce pubblicate %d\r\n", st & 0xFFFFU,
               (st & FFT_TR_ST_DONE) ? " (stop raggiunto)" : "", lsdr_fft_tr_frames());
}

static void tr_do_apply(void)
{
    int ret = lsdr_fft_tr_apply(&g_fft, 200U);
    if (ret == XST_DEVICE_BLOCK_NOT_FOUND) { xil_printf("DATA_CLK assente (comando 'I')\r\n"); return; }
    if (ret != XST_SUCCESS) { xil_printf("ripartenza traccia fallita (%d)\r\n", ret); return; }
    g_tr_last = 0;
    xil_printf("traccia ripartita: %s, K=%d%s\r\n", lsdr_tr_name[g_fft.tr_mode], g_fft.tr_k ? g_fft.tr_k : 1U,
               g_fft.tr_stop ? ", stop a K" : "");
}

static void fft_print_cfg(void)
{
    xil_printf("  N=%d  finestra %s", 1 << g_fft.log2n, lsdr_win_name[g_fft.win]);
    if (g_fft.win == LSDR_WIN_KAISER) { xil_printf(" (beta "); print_d1(g_fft.kaiser_beta); xil_printf(")"); }
    xil_printf("  %s  %s  %s  scala 2^-%d  sorgente %d\r\n", g_fft.inverse ? "IFFT" : "FFT",
               g_fft.single ? "blocco singolo" : "continuo", g_fft.shift_view ? "centrata" : "naturale",
               g_fft.out_shift, g_fft.src);
    xil_printf("  stato 0x%02x, blocchi %d\r\n", lsdr_fft_status(), lsdr_fft_frames());
    if (lsdr_fft_has_trace()) tr_print_cfg();
}

static void fft_do_apply(void)
{
    int ret = lsdr_fft_apply(&g_fft, 200U);
    if (ret == XST_DEVICE_BLOCK_NOT_FOUND) { xil_printf("DATA_CLK assente (comando 'I')\r\n"); return; }
    if (ret != XST_SUCCESS) { xil_printf("APPLY fallita (%d)\r\n", ret); return; }
    g_fft_last = 0;
    g_tr_last = 0;
    xil_printf("applicato: CG "); print_d1(20.0 * lsdr_fm_log10(g_fft.cg));
    xil_printf(" dB, ENBW "); print_d1(g_fft.enbw * 100.0); xil_printf("/100 bin\r\n");
}

static void cmd_fft(void)
{
    char buf[24];
    u32 v;
    int quit = 0;

    if (!lsdr_dsp_probe() || !lsdr_dsp_router_probe() || !lsdr_fft_probe()) {
        xil_printf("FFT non presente (serve il bitstream con la FFT)\r\n");
        return;
    }
    xil_printf("FFT. Comandi: s stato  n log2 N  w finestra  i FFT/IFFT  v lettura centrata  m modo  o scala\r\n"
               "  p sorgente  a APPLY  l leggi (picchi e rumore)  d come l + primi 32 bin  t preset prova  x ferma  q esci\r\n"
               "  traccia: r modo  k K medie  b VBW  c riparti  g leggi traccia (picchi e rumore)  u preset media\r\n");
    if (!lsdr_fft_has_trace())
        xil_printf("  (bitstream senza tracce: comandi r k b c g u non disponibili)\r\n");
    while (!quit) {
        xil_printf("FFT> ");
        switch (con_getc()) {
        case 's': xil_printf("\r\n"); fft_print_cfg(); break;
        case 'n':
            xil_printf("\r\nlog2 N (6..13): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v < 6 || v > 13) { xil_printf("annullato\r\n"); break; }
            g_fft.log2n = (int)v;
            g_fft.out_shift = (int)v - 6;               /* tono a fondo scala senza saturazione */
            xil_printf("N=%d, scala 2^-%d\r\n", 1 << v, g_fft.out_shift);
            break;
        case 'w':
            xil_printf("\r\nfinestra: 0 rettangolare  1 Hann  2 Blackman-Harris  3 flat-top  4 Kaiser: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || buf[0] < '0' || buf[0] > '4' || buf[1]) { xil_printf("annullato\r\n"); break; }
            g_fft.win = (lsdr_win_t)(buf[0] - '0');
            if (g_fft.win == LSDR_WIN_KAISER) {
                u64 b; int neg;
                if (ask_fixed("beta (es. 8.6, 13 per -120 dB): ", 3, &b, &neg) == XST_SUCCESS && !neg)
                    g_fft.kaiser_beta = (double)b / 1000.0;
            }
            xil_printf("finestra %s\r\n", lsdr_win_name[g_fft.win]);
            break;
        case 'i': g_fft.inverse ^= 1; xil_printf("\r\n%s\r\n", g_fft.inverse ? "IFFT" : "FFT"); break;
        case 'v': g_fft.shift_view ^= 1; xil_printf("\r\nlettura %s\r\n", g_fft.shift_view ? "centrata" : "naturale"); break;
        case 'm': g_fft.single ^= 1; xil_printf("\r\n%s\r\n", g_fft.single ? "blocco singolo" : "continuo"); break;
        case 'o':
            xil_printf("\r\nscala d'uscita 2^-k, k (0..15): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v > 15) { xil_printf("annullato\r\n"); break; }
            g_fft.out_shift = (int)v;
            break;
        case 'p':
            xil_printf("\r\nsorgente: 1 RX CH1  2 RX CH2  3 mixer  4 CIC  5 FIR  6 finale: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v < 1 || v >= DSP_SRC_COUNT) { xil_printf("annullato\r\n"); break; }
            g_fft.src = (int)v;
            break;
        case 'a': xil_printf("\r\n"); fft_do_apply(); break;
        case 'l': xil_printf("\r\n"); fft_show(0); break;
        case 'd': xil_printf("\r\n"); fft_show(1); break;
        case 't':
            xil_printf("\r\npreset: sorgente RX CH1 grezzo, N=1024, Blackman-Harris, continuo\r\n");
            g_fft.src = DSP_SRC_RX1; g_fft.log2n = 10; g_fft.out_shift = 4; g_fft.win = LSDR_WIN_BH4;
            g_fft.inverse = 0; g_fft.single = 0; g_fft.shift_view = 0;
            fft_do_apply();
            fft_show(0);
            break;
        case 'x': xil_printf("\r\nFFT ferma: "); print_result(lsdr_fft_stop()); break;
        case 'r':
            xil_printf("\r\nmodo traccia: 0 live  1 max hold  2 min hold  3 media di potenza  4 media logaritmica: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || buf[0] < '0' || buf[0] > '4' || buf[1]) { xil_printf("annullato\r\n"); break; }
            g_fft.tr_mode = (lsdr_tr_mode_t)(buf[0] - '0');
            xil_printf("stop dopo K blocchi? 0 = no (continua)  1 = si: ");
            if (con_readline(buf, sizeof(buf)) > 0 && (buf[0] == '0' || buf[0] == '1') && !buf[1])
                g_fft.tr_stop = buf[0] - '0';
            if (lsdr_fft_has_trace()) tr_do_apply();
            break;
        case 'k':
            xil_printf("\r\nK (1..65535, medie su 1/min(n,K)): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v < 1 || v > 65535) { xil_printf("annullato\r\n"); break; }
            g_fft.tr_k = v;
            if (lsdr_fft_has_trace()) tr_do_apply();
            break;
        case 'b': {
            u32 fs = fft_src_fs(g_fft.src);
            u64 vb; int neg;
            xil_printf("\r\n");
            if (!fs) { xil_printf("fs della sorgente non nota (AD9363 non inizializzato?)\r\n"); break; }
            if (ask_fixed("VBW [Hz]: ", 3, &vb, &neg) != XST_SUCCESS || neg || vb == 0) { xil_printf("annullato\r\n"); break; }
            g_fft.tr_k = lsdr_fft_vbw_to_k((double)fs, g_fft.log2n, (double)vb / 1000.0);
            if (g_fft.tr_mode != LSDR_TR_PAVG && g_fft.tr_mode != LSDR_TR_LAVG) g_fft.tr_mode = LSDR_TR_LAVG;
            xil_printf("K=%d (VBW effettiva ", g_fft.tr_k);
            print_d1(lsdr_fft_k_to_vbw((double)fs, g_fft.log2n, g_fft.tr_k));
            xil_printf(" Hz), %s\r\n", lsdr_tr_name[g_fft.tr_mode]);
            if (lsdr_fft_has_trace()) tr_do_apply();
            break;
        }
        case 'c': xil_printf("\r\n"); if (lsdr_fft_has_trace()) tr_do_apply(); break;
        case 'g': xil_printf("\r\n"); if (lsdr_fft_has_trace()) tr_show(); break;
        case 'u':
            xil_printf("\r\npreset: come 't' + media di potenza K=100 con stop\r\n");
            g_fft.src = DSP_SRC_RX1; g_fft.log2n = 10; g_fft.out_shift = 4; g_fft.win = LSDR_WIN_BH4;
            g_fft.inverse = 0; g_fft.single = 0; g_fft.shift_view = 0;
            g_fft.tr_mode = LSDR_TR_PAVG; g_fft.tr_k = 100; g_fft.tr_stop = 1;
            fft_do_apply();
            if (lsdr_fft_has_trace()) {
                u32 w;
                for (w = 0; w < 3000U && !(lsdr_fft_tr_status() & FFT_TR_ST_DONE); w++)
                    usleep(1000);                       /* attesa dei K blocchi della misura */
                tr_show();
            }
            break;
        case 'q': case 'Q': xil_printf("\r\n"); quit = 1; break;
        case '\r': case '\n': xil_printf("\r\n"); break;
        default: xil_printf("\r\n?\r\n"); break;
        }
    }
}

/* ------------------------------------------------------------------------ */
/* Streaming verso la DDR (PL): sotto-menu 'Z'                              */
/* ------------------------------------------------------------------------ */

static lsdr_stream_cfg_t g_str = { 1, DSP_SRC_RX1, LSDR_IQ_16, 11, 10, 0, 1 };
static const char *const str_fmt_name[3] = { "8+8 bit", "16+16 bit", "32+32 bit" };

static u32 str_bps(void)                    /* byte/s attesi dei campioni I/Q */
{
    u32 fs = fft_src_fs(g_str.src);
    u32 b = (g_str.fmt == LSDR_IQ_8) ? 2U : (g_str.fmt == LSDR_IQ_16) ? 4U : 8U;
    u32 spp = lsdr_stream_spp(&g_str);
    if (!g_str.iq_on || !fs) return 0;
    return (u32)(((u64)fs * b * (spp * b + 32U)) / ((u64)spp * b));   /* con le intestazioni */
}

static void str_print_cfg(void)
{
    lsdr_stream_stat_t st;
    u32 bps = str_bps();
    xil_printf("  I/Q %s: sorgente %d, %s, scorrimento %d, %d campioni per pacchetto", g_str.iq_on ? "si" : "no",
               g_str.src, str_fmt_name[g_str.fmt], g_str.shift, lsdr_stream_spp(&g_str));
    if (bps) { xil_printf(", flusso atteso "); print_d1((double)bps / 1e6); xil_printf(" MB/s"); }
    xil_printf("\r\n  tracce %s (una ogni %d blocchi FFT)\r\n", g_str.tr_on ? "si" : "no", g_str.tr_decim);
    lsdr_stream_stat(&st);
    xil_printf("  stato 0x%x, WP %d, RP %d, pacchetti %d (I/Q %d, tracce %d), persi I/Q %d, tracce %d\r\n",
               st.status, st.wp, st.rp, st.pkts, st.iq_pkts, st.tr_pkts, st.iq_drop, st.tr_drop);
}

static int str_start(void)
{
    int ret = lsdr_stream_start(&g_str, 200U);
    if (ret == XST_DEVICE_BLOCK_NOT_FOUND) { xil_printf("DATA_CLK assente (comando 'I')\r\n"); return ret; }
    if (ret != XST_SUCCESS) { xil_printf("avvio fallito (%d)\r\n", ret); return ret; }
    xil_printf("streaming avviato\r\n");
    return ret;
}

/* consumatore di prova sul processore: legge le intestazioni dal buffer, controlla sequenza e continuita',
 * misura il flusso per 'secs' secondi */
static void str_measure(u32 secs)
{
    XTime t0, t1, tend;
    u32 rp = lsdr_stream_wp(), seq_exp = 0, spp = lsdr_stream_spp(&g_str);
    u32 n_iq = 0, n_tr = 0, d_iq = 0, d_tr = 0, errs = 0, maxfill = 0, first = 1, peek = 0;
    u32 ts_exp = 0, blk_exp = 0;
    u64 bytes = 0;
    s32 pk[8];

    lsdr_stream_set_rp(rp);
    XTime_GetTime(&t0);
    tend = t0 + (XTime)secs * COUNTS_PER_SECOND;
    for (;;) {
        u32 wp = lsdr_stream_wp(), fill = wp - rp;
        XTime_GetTime(&t1);
        if (t1 >= tend) break;
        if (fill > maxfill) maxfill = fill;
        while (rp != wp) {
            u64 w0 = *lsdr_stream_ptr(rp), w1 = *lsdr_stream_ptr(rp + 8U), w2 = *lsdr_stream_ptr(rp + 16U);
            u32 len = (u32)(w0 >> 32), typ = (u32)(w0 >> 16) & 0xFFU, seq = (u32)w1, drops = (u32)(w1 >> 32);
            if ((w0 & 0xFFFFU) != STR_PKT_MAGIC || len < 32U || (len & 7U) || len > wp - rp) {
                errs++;
                xil_printf("intestazione non valida a %d (%08x %08x)\r\n", rp, (u32)(w0 >> 32), (u32)w0);
                rp = wp;
                break;
            }
            if (!first && seq != seq_exp) errs++;
            seq_exp = seq + 1U;
            if (typ == STR_PKT_IQ) {
                u32 ts = (u32)w2;
                if (!first && n_iq && ts != ts_exp + drops * spp) errs++;
                ts_exp = ts + spp;
                if (n_iq) d_iq += drops;            /* le perdite riportate dal primo pacchetto sono
                                                       precedenti alla misura */
                n_iq++;
                if (!peek) {
                    int k;
                    for (k = 0; k < 4; k++) {
                        u64 w = *lsdr_stream_ptr(rp + 32U + 8U * (u32)k);
                        if (g_str.fmt == LSDR_IQ_16) { pk[2 * k] = (s16)(w & 0xFFFF); pk[2 * k + 1] = (s16)((w >> 16) & 0xFFFF); }
                        else if (g_str.fmt == LSDR_IQ_8) { pk[2 * k] = (s8)(w & 0xFF); pk[2 * k + 1] = (s8)((w >> 8) & 0xFF); }
                        else { pk[2 * k] = (s32)(w & 0xFFFFFFFFULL); pk[2 * k + 1] = (s32)(w >> 32); }
                    }
                    peek = 1;
                }
            } else if (typ == STR_PKT_TRACE) {
                u32 blk = (u32)w2;
                if (n_tr && blk != blk_exp + drops * g_str.tr_decim) errs++;
                blk_exp = blk + g_str.tr_decim;
                if (n_tr) d_tr += drops;
                n_tr++;
            } else {
                errs++;
            }
            first = 0;
            bytes += len;
            rp += len;
        }
        lsdr_stream_set_rp(rp);
    }
    {
        double dt = (double)(t1 - t0) / (double)COUNTS_PER_SECOND;
        lsdr_stream_stat_t st;
        lsdr_stream_stat(&st);
        xil_printf("in %d s: %d pacchetti I/Q (persi %d), %d tracce (perse %d), ", secs, n_iq, d_iq, n_tr, d_tr);
        print_d1((double)bytes / dt / 1e6);
        xil_printf(" MB/s, riempimento massimo %d KB, errori %d%s\r\n", maxfill / 1024U, errs,
                   (st.status & STR_ST_AXI_ERR) ? ", ERRORE AXI" : "");
        if (peek)
            xil_printf("  primi campioni I/Q: (%d,%d) (%d,%d) (%d,%d) (%d,%d)\r\n",
                       pk[0], pk[1], pk[2], pk[3], pk[4], pk[5], pk[6], pk[7]);
    }
}

static void cmd_stream(void)
{
    char buf[24];
    u32 v;
    int quit = 0;

    if (!lsdr_stream_probe()) {
        xil_printf("streaming non presente (serve il bitstream con lo streaming)\r\n");
        return;
    }
    if (strnet_active()) {
        xil_printf("streaming verso il PC in corso: va fermato dal PC (STREAM_STOP) prima di usare questo menu\r\n");
        return;
    }
    xil_printf("Streaming -> DDR. Comandi: s stato  p sorgente  f formato  w pacchetto  r tracce  a avvia  x ferma\r\n"
               "  m misura (consumatore sul processore)  z preset prova  q esci\r\n");
    while (!quit) {
        xil_printf("STR> ");
        switch (con_getc()) {
        case 's': xil_printf("\r\n"); str_print_cfg(); break;
        case 'p':
            xil_printf("\r\nsorgente I/Q: 0 nessuna  1 RX CH1  2 RX CH2  3 mixer  4 CIC  5 FIR  6 finale: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v >= DSP_SRC_COUNT) { xil_printf("annullato\r\n"); break; }
            g_str.src = (int)v; g_str.iq_on = (v != 0);
            break;
        case 'f':
            xil_printf("\r\nformato: 0 = 8+8 bit  1 = 16+16 bit  2 = 32+32 bit: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || buf[0] < '0' || buf[0] > '2' || buf[1]) { xil_printf("annullato\r\n"); break; }
            g_str.fmt = (lsdr_iq_fmt_t)(buf[0] - '0');
            if (g_str.fmt != LSDR_IQ_32) {
                xil_printf("scorrimento a destra (0..23; sorgenti grezze x2048: 11 = valori a 12 bit): ");
                if (con_readline(buf, sizeof(buf)) > 0 && parse_dec(buf, &v) == XST_SUCCESS && v <= 23) g_str.shift = (int)v;
            }
            break;
        case 'w':
            xil_printf("\r\nlog2 parole da 64 bit per pacchetto I/Q (6..10): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v < 6 || v > 10) { xil_printf("annullato\r\n"); break; }
            g_str.log2w = (int)v;
            break;
        case 'r':
            xil_printf("\r\ntracce: 0 = no, M >= 1 = una ogni M blocchi FFT: ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v > 65535) { xil_printf("annullato\r\n"); break; }
            g_str.tr_on = (v != 0); g_str.tr_decim = v ? v : 1U;
            break;
        case 'a': xil_printf("\r\n"); str_start(); break;
        case 'x': xil_printf("\r\nstreaming fermo: "); print_result(lsdr_stream_stop(200U)); break;
        case 'm':
            xil_printf("\r\nsecondi (1..60): ");
            if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v < 1 || v > 60) { xil_printf("annullato\r\n"); break; }
            str_measure(v);
            break;
        case 'z':
            xil_printf("\r\npreset: RX CH1 grezzo, 16 bit, scorrimento 11, pacchetti da 8 KB, senza tracce, misura 2 s\r\n");
            g_str.iq_on = 1; g_str.src = DSP_SRC_RX1; g_str.fmt = LSDR_IQ_16; g_str.shift = 11; g_str.log2w = 10;
            g_str.tr_on = 0; g_str.tr_decim = 1;
            if (str_start() == XST_SUCCESS) { str_print_cfg(); str_measure(2U); }
            break;
        case 'q': case 'Q': xil_printf("\r\n"); quit = 1; break;
        case '\r': case '\n': xil_printf("\r\n"); break;
        default: xil_printf("\r\n?\r\n"); break;
        }
    }
}

static void print_help(void)
{
    xil_printf(
        "\r\nComandi:\r\n"
        "  h  questo aiuto           t  self-test completo\r\n"
        "  i  scansione I2C          v  tensioni/temperature AD7291\r\n"
        "  x  XADC Zynq              e  PHY Ethernet\r\n"
        "  f  misura frequenze       F  monitor frequenze continuo (tasto = stop)\r\n"
        "  a  AD9363 reset + ID      r  leggi registro AD9363\r\n"
        "  w  scrivi registro AD9363 d  DAC VCTCXO (0..255)\r\n"
        "  l  inverte LED1\r\n"
        "AD9363 (driver):\r\n"
        "  I  inizializza            s  stato\r\n"
        "  o  RX LO                  O  TX LO\r\n"
        "  R  sample rate            b  banda RF RX     B  banda RF TX\r\n"
        "  g  guadagno RX            G  modo guadagno   T  attenuazione TX\r\n"
        "Interfaccia dati LVDS (PL):\r\n"
        "  p  stato ADIF             u  tuning RX (PRBS) U  tuning TX (loopback)\r\n"
        "  y  sorgente TX            c  cattura + statistiche + picco\r\n"
        "  C  come 'c' + primi 32 campioni   L  loopback digitale TX->RX nel chip\r\n"
        "Catena DSP (PL):\r\n"
        "  D  sotto-menu DSP: NCO, CIC, FIR, semibanda, APPLY, cattura, preset prova\r\n"
        "  S  sotto-menu FFT: N, finestra, IFFT, sorgente, lettura picchi e rumore in dBFS\r\n"
        "  Z  sotto-menu streaming -> DDR: sorgente, formato, tracce, misura del flusso\r\n"
        "Ethernet (canale verso PC, IP 192.168.50.2):\r\n"
        "  E  sotto-menu Ethernet: stato, contatori, ARP, ritardi RGMII\r\n"
        "     comandi dal PC: UDP porta 50000 (pc/lsdr/lsdr_net.py)\r\n"
        "Diagnostica:\r\n"
        "  X  prova del percorso di errore dell'init (guasto SPI iniettato)\r\n");
}

static void cmd_ad_read(void)
{
    char buf[16];
    u32 addr;
    u8 v;

    xil_printf("indirizzo (hex 000..3FF): ");
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_hex(buf, &addr) != XST_SUCCESS || addr > 0x3FF) {
        xil_printf("annullato\r\n");
        return;
    }
    if ((lsdr_ad9363_ready() ? lsdr_ad9363_reg_read((u16)addr, &v)
                             : (ad9363_spi_read((u16)addr, &v) == XST_SUCCESS ? 0 : -1)) != 0)
        xil_printf("errore SPI\r\n");
    else
        xil_printf("AD9363[0x%03x] = 0x%02x\r\n", addr, v);
}

static void cmd_ad_write(void)
{
    char buf[16];
    u32 addr, val;
    u8 rb;

    xil_printf("indirizzo (hex 000..3FF): ");
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_hex(buf, &addr) != XST_SUCCESS || addr > 0x3FF) {
        xil_printf("annullato\r\n");
        return;
    }
    xil_printf("valore (hex 00..FF): ");
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_hex(buf, &val) != XST_SUCCESS || val > 0xFF) {
        xil_printf("annullato\r\n");
        return;
    }
    if (ad9363_spi_write((u16)addr, (u8)val) != XST_SUCCESS ||
        ad9363_spi_read((u16)addr, &rb) != XST_SUCCESS) {
        xil_printf("errore SPI\r\n");
        return;
    }
    xil_printf("AD9363[0x%03x] <- 0x%02x, riletto 0x%02x\r\n", addr, val, rb);
}

static void cmd_dac(void)
{
    char buf[16];
    u32 v;

    xil_printf("DAC attuale: %d. Nuovo valore (0..255): ", lsdr_dac_get() & 0xFFU);
    if (con_readline(buf, sizeof(buf)) <= 0 || parse_dec(buf, &v) != XST_SUCCESS || v > 255) {
        xil_printf("annullato\r\n");
        return;
    }
    if (lsdr_dac_write((u8)v, 0) != XST_SUCCESS)
        xil_printf("errore DAC\r\n");
    else
        xil_printf("DAC VCTCXO = %d (attendere 2 s per la misura con 'f')\r\n", v);
}

static void cmd_freq_monitor(void)
{
    lsdr_freq_t f;

    xil_printf("monitor frequenze, premere un tasto per uscire\r\n");
    while (!con_ready()) {
        if (lsdr_freq_measure(&f, FREQ_TIMEOUT_MS) != XST_SUCCESS) {
            xil_printf("frequenzimetro fermo\r\n");
            return;
        }
        print_freq(&f);
        xil_printf("\r\n");
    }
    (void)con_getc();
}

/* ------------------------------------------------------------------------ */

int main(void)
{
    XTime t_now, t_led = 0;
    const XTime led_period = COUNTS_PER_SECOND / 4;
    u32 led = 0;
    u8 found[16];

    /* stdout senza buffer: i messaggi del driver ADI (printf) escono subito,
       anche se il programma si blocca subito dopo */
    setvbuf(stdout, NULL, _IONBF, 0);

    xil_printf("\r\n\r\n%s %s  (build " __DATE__ " " __TIME__ ")\r\n", FW_NAME, FW_VERSION);

    if (gpio_init() != XST_SUCCESS) xil_printf("ERRORE: init GPIO MIO\r\n");
    phy_reset();
    if (mdio_init() != XST_SUCCESS) xil_printf("ERRORE: init MDIO\r\n");
    if (eth_start() != XST_SUCCESS) xil_printf("ERRORE: init Ethernet\r\n");
    else xil_printf("Ethernet: IP 192.168.50.2/24, MAC 02:4c:53:44:52:01, comandi su UDP %d (link in negoziazione)\r\n",
                    LSDR_CMD_PORT);
    if (xadc_init() != XST_SUCCESS) xil_printf("ERRORE: init XADC\r\n");
    if (i2c_init(100000) != XST_SUCCESS) xil_printf("ERRORE: init I2C0\r\n");

    run_selftest();
    print_help();
    xil_printf("> ");

    for (;;) {
        XTime_GetTime(&t_now);
        if (t_now - t_led >= led_period) {
            t_led = t_now;
            led ^= 1U;
            lsdr_led_set((lsdr_rd(LSDR_REG_LED) & 2U) | led);
        }

        bg_poll();
        if (!con_ready())
            continue;

        switch (con_getc()) {
        case 'h': case '?': print_help(); break;
        case 't': run_selftest(); break;
        case 'i': cmd_i2c_scan(found, 16); break;
        case 'v': cmd_ad7291_all(); break;
        case 'x': test_xadc(); break;
        case 'e': test_phy(); break;
        case 'f': test_freq(); break;
        case 'F': cmd_freq_monitor(); break;
        case 'a': test_ad9363(); break;     /* con driver attivo: solo lettura ID */
        case 'r': cmd_ad_read(); break;
        case 'w': cmd_ad_write(); break;
        case 'd': cmd_dac(); break;
        case 'l': lsdr_led_set(lsdr_rd(LSDR_REG_LED) ^ 2U); break;
        case 'I': cmd_ad_init(); break;
        case 's': cmd_ad_status(); break;
        case 'o': cmd_ad_lo(0); break;
        case 'O': cmd_ad_lo(1); break;
        case 'R': cmd_ad_rate(); break;
        case 'b': cmd_ad_bw(0); break;
        case 'B': cmd_ad_bw(1); break;
        case 'g': cmd_ad_gain(); break;
        case 'G': cmd_ad_gc(); break;
        case 'T': cmd_ad_atten(); break;
        case 'p': cmd_adif_status(); break;
        case 'u': cmd_tune(0); break;
        case 'U': cmd_tune(1); break;
        case 'y': cmd_tx_src(); break;
        case 'c': cmd_capture(0); break;
        case 'C': cmd_capture(1); break;
        case 'L': cmd_loopback(); break;
#if LSDR_WITH_USB
        case 'k': cmd_usb(); break;
#endif
        case 'E': cmd_eth(); break;
        case 'D': cmd_dsp(); break;
        case 'S': cmd_fft(); break;
        case 'Z': cmd_stream(); break;
        case 'X': cmd_fault_test(); break;
        case '\r': case '\n': break;
        default: xil_printf("comando sconosciuto, 'h' per l'aiuto\r\n"); break;
        }
        xil_printf("> ");
    }
    return 0;
}
