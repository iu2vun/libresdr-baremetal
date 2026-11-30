"""Motore dell'analizzatore di spettro LibreSDR: dai parametri utente (centro, span, RBW, VBW, rivelatore)
alla configurazione della catena PL (DDC, FFT, finestra, traccia, streaming) e ritorno.

Le formule (parametri del CIC, finestre e loro quantizzazione, riferimento in dBFS, VBW -> K) sono le stesse
del firmware (lsdr_dsp.c, lsdr_fft.c), cosi' PC e console danno gli stessi numeri.
"""
from __future__ import annotations

import math
import struct
import time
from dataclasses import dataclass, field

import numpy as np

from lsdr_net import IQ_8, SRC_OUT, SRC_RX1, LibreSDR, LsdrError

# ---- registri (fw/sw/bringup/src/lsdr_regs.h) ----
ADIF_BASE, ADIF_STATUS, ADIF_ST_DCLK = 0x1000, 0x008, 1
ADIF_CLEAR = 0x00C
DSP = 0x2000
DSP_CTRL, DSP_APPLY, DSP_STATUS = 0x00C, 0x010, 0x014
DSP_NCO_INC, DSP_NCO_POFF, DSP_CIC_RM1, DSP_CIC_SH, DSP_CIC_C, DSP_COEF0 = 0x020, 0x024, 0x028, 0x02C, 0x030, 0x080
DSP_CTRL_EN, DSP_CTRL_HB = 1, 2
DSP_ST_APPLY_BUSY = 2
RTR = 0x3000
RTR_DST_SEL0, RTR_DST_FFT = 0x040, 1
FFT = 0x4000
FFT_CTRL, FFT_APPLY, FFT_STATUS, FFT_LOG2N, FFT_OUT_SHIFT = 0x00C, 0x010, 0x014, 0x018, 0x01C
FFT_WIN_ADDR, FFT_WIN_DATA, FFT_TR_CTRL, FFT_TR_COUNT = 0x024, 0x028, 0x030, 0x034
FFT_CTRL_EN, FFT_CTRL_WIN = 1, 4
FFT_ST_APPLY_BUSY = 2
FFT_WIN_ONE = 131072
DSP_R_MAX = 8192

COEF_COMP = (445, -1298, 764, 1578, -986, -4352, -5989, 85223, -5989, -4352, -986, 1578, 764, -1298, 445)

# ---- scelte dell'analizzatore ----
FS_AD = 30_720_000             # campionamento dell'AD9363 (fisso in questa versione)
RX_BW = 18_000_000             # banda analogica RX
USABLE = 0.8                   # frazione utile della banda dopo DDC (semibanda: 0..0,4 fs_out)
SPAN_DDC_MAX = USABLE * FS_AD / 2          # 12,288 MHz: sopra si usa il campionamento grezzo
SPAN_MAX = USABLE * FS_AD                   # 24,576 MHz
SPAN_MIN = USABLE * FS_AD / (2 * DSP_R_MAX)  # ~1,5 kHz
LO_MIN, LO_MAX = 325e6, 3800e6              # AD9363 (modo standard)
TRACE_RATE = 25.0                           # tracce al secondo verso il PC
MIN_DECIM = 2                               # PL con un solo buffer tracce (STR VERSION 1); 1 con VERSION >= 2
OFFSET_MAX = 6e6               # LO spostato al massimo di 6 MHz (banda analogica 18 MHz)

WINDOWS = ("rettangolare", "Hann", "Blackman-Harris 4", "flat-top", "Kaiser")
WIN_RECT, WIN_HANN, WIN_BH4, WIN_FLATTOP, WIN_KAISER = range(5)
TRACE_MODES = ("live", "max hold", "min hold", "media di potenza", "media logaritmica")
TR_LIVE, TR_MAX, TR_MIN, TR_PAVG, TR_LAVG = range(5)


def cic_params(r: int, g: int = 0) -> tuple[int, int]:
    """Scala del CIC 5 stadi per decimazione r e guadagno 2^g (come lsdr_dsp_cic_params)."""
    gt = r ** 5
    ceil_l = (gt - 1).bit_length()
    sh = ceil_l - g
    c = min((2 ** (ceil_l + 17) + gt // 2) // gt, 0x3FFFF)
    return sh, c


def window_q(win: int, n: int, beta: float = 9.0) -> tuple[np.ndarray, float, float]:
    """Finestra quantizzata come la scrive il firmware; restituisce (valori interi, CG, ENBW in bin)."""
    k = np.arange(n, dtype=np.float64)
    x = 2 * np.pi * k / n
    if win == WIN_HANN:
        w = 0.5 - 0.5 * np.cos(x)
    elif win == WIN_BH4:
        w = 0.35875 - 0.48829 * np.cos(x) + 0.14128 * np.cos(2 * x) - 0.01168 * np.cos(3 * x)
    elif win == WIN_FLATTOP:
        w = (0.21557895 - 0.41663158 * np.cos(x) + 0.277263158 * np.cos(2 * x)
             - 0.083578947 * np.cos(3 * x) + 0.006947368 * np.cos(4 * x))
    elif win == WIN_KAISER:
        r = 2 * k / n - 1
        w = np.i0(beta * np.sqrt(np.clip(1 - r * r, 0, None))) / np.i0(beta)
    else:
        return np.zeros(0, dtype=np.int64), 1.0, 1.0
    q = np.clip(np.floor(w * FFT_WIN_ONE + 0.5), 0, FFT_WIN_ONE - 1).astype(np.int64)
    wq = q / FFT_WIN_ONE
    cg = wq.sum() / n
    enbw = n * (wq * wq).sum() / wq.sum() ** 2
    return q, float(cg), float(enbw)


@dataclass
class Settings:
    center_hz: float = 433.92e6
    span_hz: float = 2e6
    rbw_hz: float = 0.0            # 0 = automatica
    vbw_hz: float = 0.0            # 0 = automatica (= RBW: nessuna media)
    trace_mode: int = TR_LIVE
    window: int = WIN_BH4
    gain_db: int = 40
    agc: bool = False


@dataclass
class Plan:
    raw: bool                      # True: campioni grezzi dell'AD9363, False: dopo la DDC
    r: int                         # decimazione CIC (DDC)
    fs_fft: float                  # campionamento all'ingresso dell'FFT
    log2n: int
    out_shift: int
    window: int
    cg: float
    enbw: float
    rbw: float                     # RBW effettiva
    k: int                         # K della media (1 = nessuna)
    vbw: float                     # VBW effettiva
    trace_mode: int
    trace_decim: int               # una traccia ogni M blocchi verso il PC
    center_hz: float
    span_hz: float
    lo_offset: float = 0.0         # LO - centro: la continua dell'ADC cade a +offset, fuori span, su un nullo del CIC
    rbw_req: float = 0.0
    win_q: np.ndarray = field(repr=False, default_factory=lambda: np.zeros(0))

    @property
    def n(self) -> int:
        return 1 << self.log2n

    @property
    def ref_db(self) -> float:
        """dB da sottrarre al valore della traccia (in dB) per avere dBFS (come lsdr_fft_tr_dbfs)."""
        return 20 * math.log10(8388608.0 * self.n * self.cg / (1 << self.out_shift))

    def freqs(self) -> np.ndarray:
        n = self.n
        return self.center_hz + (np.arange(n) - n // 2) * (self.fs_fft / n)


def make_plan(s: Settings) -> Plan:
    span = min(max(s.span_hz, SPAN_MIN), SPAN_MAX)
    if span > SPAN_DDC_MAX:
        raw, r, fs_fft = True, 1, float(FS_AD)
    else:
        raw = False
        r = int(max(1, min(DSP_R_MAX, math.floor(USABLE * FS_AD / (2 * span)))))
        fs_fft = FS_AD / (2 * r)
    _, cg0, enbw0 = window_q(s.window, 1024)
    rbw_req = s.rbw_hz if s.rbw_hz > 0 else span / 400.0
    n_req = enbw0 * fs_fft / rbw_req
    log2n = int(min(13, max(6, math.ceil(math.log2(max(n_req, 1))))))
    n = 1 << log2n
    q, cg, enbw = window_q(s.window, n)
    rbw = enbw * fs_fft / n
    out_shift = max(0, log2n - 7)
    fb = fs_fft / n                                   # blocchi FFT al secondo
    if s.vbw_hz > 0 and s.vbw_hz < rbw:
        k = int(min(65535, max(1, round(fb / (2 * math.pi * s.vbw_hz)))))
    else:
        k = 1
    vbw = fb / (2 * math.pi * k) if k > 1 else rbw
    mode = s.trace_mode
    if k > 1 and mode == TR_LIVE:
        mode = TR_PAVG                                 # VBW stretta senza modo scelto: media di potenza
    # almeno 2: il PL ha un solo buffer per le tracce e con span stretti una traccia occupa un blocco intero
    decim = int(max(MIN_DECIM, math.ceil(fb / TRACE_RATE)))
    # offset del LO: solo con la DDC e CIC che decima abbastanza (il nullo a fs/R deve stare in banda analogica)
    off = 0.0
    if not raw and FS_AD / r <= OFFSET_MAX:
        off = FS_AD / r
        if s.center_hz + off > LO_MAX:
            off = -off
    return Plan(raw, r, fs_fft, log2n, out_shift, s.window, cg, enbw, rbw, k, vbw, mode, decim,
                s.center_hz, span, off, s.rbw_hz, q)


def rbw_note(p: Plan) -> str:
    """Testo di avviso se la RBW richiesta non e' raggiungibile con lo span scelto ('' se va bene)."""
    if p.rbw_req <= 0 or abs(p.rbw / p.rbw_req - 1) < 0.35:
        return ""
    if p.rbw > p.rbw_req:
        smax = USABLE * p.rbw_req * 8192 / p.enbw
        return ("RBW %s non raggiungibile con questo span: minima %s. Per %s serve span \u2264 %s." %
                (fmt_hz(p.rbw_req), fmt_hz(p.rbw), fmt_hz(p.rbw_req), fmt_hz(smax))).replace("\\u2264", "\u2264")
    return "RBW %s troppo larga per questo span: massima %s (FFT da 64 punti)." % (fmt_hz(p.rbw_req), fmt_hz(p.rbw))


# ---------------------------------------------------------------------------------------------------------
class Analyzer:
    """Comanda la scheda: prepara l'AD9363 e applica un Plan alla catena PL."""

    def __init__(self, sdr: LibreSDR):
        self.sdr = sdr
        self.plan: Plan | None = None
        self.streaming = False

    # --- utilita' registri ---
    def _wait_clear(self, addr: int, mask: int, timeout: float = 1.0, what: str = "") -> None:
        t = time.perf_counter()
        while self.sdr.rd(addr) & mask:
            if time.perf_counter() - t > timeout:
                raise IOError("tempo scaduto in attesa di " + (what or "0x%05x" % addr))
            time.sleep(0.002)

    def prepare(self, log=print, force_tune: bool = False) -> None:
        """AD9363 inizializzato a 30,72 MS/s con taratura LVDS (solo se serve)."""
        global MIN_DECIM
        MIN_DECIM = 1 if self.sdr.rd(STR + 0x004) >= 2 else 2   # doppio buffer delle tracce nel PL
        st = self.sdr.ad_status()
        tune = force_tune
        if not st["ready"]:
            log("Inizializzazione AD9363…")
            self.sdr.ad_init()
            st = self.sdr.ad_status()
            tune = True
        if st["rx_fs_hz"] != FS_AD:
            log("Campionamento %.2f MS/s…" % (FS_AD / 1e6))
            self.sdr.set_rate(FS_AD)
            tune = True
        if tune:                                   # i ritardi LVDS vanno ritarati dopo init o cambio di rate
            log("Taratura LVDS…")
            self.sdr.tune()
            if st["fdd"]:
                self.sdr.tune(tx=True)
            self.sdr.wr(ADIF_BASE + ADIF_CLEAR, 1)  # azzera i flag d'errore rimasti dai transitori
        if abs(st["rx_bw_hz"] - RX_BW) > 1000:
            self.sdr.set_rx_bw(RX_BW)
        if not self.sdr.rd(ADIF_BASE + ADIF_STATUS) & ADIF_ST_DCLK:
            raise IOError("DATA_CLK assente: l'interfaccia LVDS non riceve il clock dall'AD9363")

    def set_rx(self, s: Settings, p: Plan | None = None) -> float:
        """LO (centro + offset del piano) e guadagno; restituisce lo scarto LO reale - centro."""
        if not (LO_MIN <= s.center_hz <= LO_MAX):
            raise ValueError("frequenza centrale fuori gamma AD9363 (%.0f–%.0f MHz)" % (LO_MIN / 1e6, LO_MAX / 1e6))
        off = p.lo_offset if p is not None else 0.0
        self.sdr.set_rx_lo(int(round(s.center_hz + off)))
        lo = self.sdr.ad_status()["rx_lo_hz"]
        if s.agc:
            self.sdr.set_gc_mode(0, 2)                 # AGC lento
        else:
            self.sdr.set_gc_mode(0, 0)                 # manuale
            self.sdr.set_rx_gain(0, int(s.gain_db))
        return lo - s.center_hz

    def stop_stream(self) -> None:
        if self.streaming:
            try:
                self.sdr.stream_stop()
            finally:
                self.streaming = False

    def apply(self, p: Plan, port: int, lo_err: float = 0.0) -> None:
        """Ferma lo streaming, configura DDC, FFT, finestra e traccia, riparte verso la porta UDP 'port'.
        lo_err = LO reale - centro (da set_rx): l'NCO lo riporta a zero, cosi' il centro torna a 0 Hz."""
        sdr = self.sdr
        self.stop_stream()
        # DDC: NCO = -(LO - centro), CIC R, semibanda attivo, FIR di compensazione
        if not p.raw:
            sh, c = cic_params(p.r, 0)
            inc = int(round(-lo_err / FS_AD * 2 ** 32)) & 0xFFFFFFFF
            sdr.wr_block(DSP + DSP_COEF0, [v & 0x3FFFF for v in COEF_COMP])
            sdr.wr_block(DSP + DSP_NCO_INC, [inc, 0, p.r - 1, sh, c])
            sdr.wr(DSP + DSP_CTRL, DSP_CTRL_EN | DSP_CTRL_HB)
            sdr.wr(DSP + DSP_APPLY, 1)
            self._wait_clear(DSP + DSP_STATUS, DSP_ST_APPLY_BUSY, what="APPLY della DDC")
        # FFT: ferma, finestra, traccia, sorgente, N, scala, avvio
        sdr.wr(FFT + FFT_CTRL, 0)
        sdr.wr(FFT + FFT_APPLY, 1)
        self._wait_clear(FFT + FFT_STATUS, FFT_ST_APPLY_BUSY, what="arresto FFT")
        if p.window != WIN_RECT:
            sdr.wr(FFT + FFT_WIN_ADDR, 0)
            sdr.wr_fixed(FFT + FFT_WIN_DATA, [int(v) for v in p.win_q])
        sdr.wr(FFT + FFT_TR_CTRL, p.trace_mode & 7)
        sdr.wr(FFT + FFT_TR_COUNT, p.k & 0xFFFF)
        sdr.wr(RTR + RTR_DST_SEL0 + 4 * RTR_DST_FFT, SRC_RX1 if p.raw else SRC_OUT)
        sdr.wr(FFT + FFT_LOG2N, p.log2n)
        sdr.wr(FFT + FFT_OUT_SHIFT, p.out_shift)
        sdr.wr(FFT + FFT_CTRL, FFT_CTRL_EN | (FFT_CTRL_WIN if p.window != WIN_RECT else 0))
        sdr.wr(FFT + FFT_APPLY, 1)
        self._wait_clear(FFT + FFT_STATUS, FFT_ST_APPLY_BUSY, what="APPLY dell'FFT")
        # streaming: solo tracce
        sdr.stream_start(port, src=SRC_OUT, fmt=IQ_8, shift=16, log2w=7, iq=False, trace_decim=p.trace_decim)
        self.streaming = True
        self.plan = p

    def restart_trace(self, p: Plan) -> None:
        """Nuovo modo/K della traccia senza toccare FFT e streaming."""
        self.sdr.wr(FFT + FFT_TR_CTRL, p.trace_mode & 7)
        self.sdr.wr(FFT + FFT_TR_COUNT, p.k & 0xFFFF)
        self.sdr.wr(FFT + 0x038, 1)                     # TR_APPLY
        if self.plan is not None:
            self.plan.trace_mode, self.plan.k, self.plan.vbw = p.trace_mode, p.k, p.vbw


# ---------------------------------------------------------------------------------------------------------
# Configurazione manuale della catena (sinottico)
# ---------------------------------------------------------------------------------------------------------
ADIF_CTRL, ADIF_DCLK_KHZ, ADIF_TONE_INC, ADIF_TONE_AMP = 0x004, 0x010, 0x020, 0x024
ADIF_ST_SAMPLES, ADIF_ST_FRAME_ERR = 4, 2
DSP_CAP_CTRL, DSP_CAP_LEN, DSP_CAP_STAT, DSP_CAP_MEM = 0x040, 0x044, 0x04C, 0x10000
DSP_CTRL_CH2 = 4
DSP_ST_RUN, DSP_ST_OVF_CIC, DSP_ST_OVF_FIR, DSP_ST_OVF_HB = 1, 4, 8, 16
FFT_CTRL_INV = 2
FFT_ST_RUN, FFT_ST_SAT = 1, 16
FFT_TR_APPLY, FFT_TR_STATUS = 0x038, 0x03C
STR = 0x5000
STR_PKTS, STR_IQ_DROP, STR_TR_DROP = 0x028, 0x02C, 0x030
RTR_DST_CAPTURE, RTR_DST_STREAM = 0, 2

SOURCES = ("nessuna", "RX grezzo", "—", "mixer", "CIC", "FIR", "uscita DDC")   # 2: era RX CH2 (PL 4.15: un canale)
TX_SOURCES = ("zero", "tono", "PRBS", "loopback RX", "DUC")
FIR_PRESETS = ("passante", "compensazione CIC", "personalizzato")
COEF_PASS = (65536,) + (0,) * 14
STREAM_FMT = ("8+8 bit", "16+16 bit", "32+32 bit")


@dataclass
class Chain:
    """Tutti i parametri della catena RX/TX nella FPGA (piu' LO e guadagno dell'AD9363)."""
    lo_hz: float = 433.92e6
    gain_db: int = 40
    agc: bool = False
    tx_src: int = 0
    tone_hz: float = 960e3
    tone_amp: int = 1500
    ddc_en: bool = True
    ch2: bool = False
    nco_hz: float = 0.0
    nco_deg: float = 0.0
    cic_r: int = 16
    cic_g: int = 0
    fir_preset: int = 1
    fir_coef: tuple = COEF_COMP
    hb: bool = True
    src_cap: int = 6
    src_fft: int = 6
    src_str: int = 6
    cap_len: int = 4096
    log2n: int = 10
    window: int = WIN_BH4
    kaiser_beta: float = 9.0
    inverse: bool = False
    out_shift: int = 3
    tr_mode: int = TR_LIVE
    tr_k: int = 1
    tr_stop: bool = False
    st_fmt: int = 1
    st_shift: int = 11
    st_log2w: int = 10
    st_tr_decim: int = 0           # 0 = automatico (~25 tracce/s)


def fs_at(c: Chain, src: int) -> float:
    """Campionamento della sorgente del router 'src'."""
    if src in (1, 2, 3):
        return float(FS_AD)
    fs = FS_AD / max(1, c.cic_r)
    if src == 6 and c.hb:
        fs /= 2
    return fs


def center_at(c: Chain, src: int, lo_hz: float) -> float:
    """Frequenza RF che cade a 0 Hz per la sorgente 'src' (dopo il mixer: LO + f_NCO)."""
    return lo_hz if src in (1, 2) else lo_hz + c.nco_hz


def chain_trace_decim(c: Chain) -> int:
    if c.st_tr_decim > 0:
        return max(MIN_DECIM, c.st_tr_decim)
    fb = fs_at(c, c.src_fft) / (1 << c.log2n)
    return int(max(MIN_DECIM, math.ceil(fb / TRACE_RATE)))


def read_chain(sdr: LibreSDR, prev: Chain | None = None) -> Chain:
    """Legge dalla FPGA (e dall'AD9363) la configurazione attuale. La finestra FFT non si rilegge:
    resta quella di 'prev' se la finestra e' attiva."""
    c = Chain() if prev is None else Chain(**prev.__dict__)
    st = sdr.ad_status()
    if st["ready"]:
        c.lo_hz = float(st["rx_lo_hz"])
        c.gain_db = int(st["rx_gain_db"][0])
        c.agc = st["gc_mode"][0] != 0
    ctrl = sdr.rd(ADIF_BASE + ADIF_CTRL)
    c.tx_src = (ctrl >> 4) & 7
    inc, amp = sdr.rd_block(ADIF_BASE + ADIF_TONE_INC, 2)
    inc = inc - (1 << 32) if inc & 0x80000000 else inc
    c.tone_hz = inc * FS_AD / 2 ** 32
    c.tone_amp = amp & 0x7FF
    d = sdr.rd_block(DSP, 0x34 // 4 + 1)
    dctrl = d[DSP_CTRL // 4]
    c.ddc_en = bool(dctrl & DSP_CTRL_EN)
    c.hb = bool(dctrl & DSP_CTRL_HB)
    c.ch2 = False                                  # catena a un canale (PL 4.15)
    ninc = d[DSP_NCO_INC // 4]
    ninc = ninc - (1 << 32) if ninc & 0x80000000 else ninc
    c.nco_hz = ninc * FS_AD / 2 ** 32
    c.nco_deg = d[DSP_NCO_POFF // 4] * 360.0 / 2 ** 32
    c.cic_r = (d[DSP_CIC_RM1 // 4] & 0x1FFF) + 1
    sh = d[DSP_CIC_SH // 4] & 0x7F
    c.cic_g = ((c.cic_r ** 5) - 1).bit_length() - sh
    coef = sdr.rd_block(DSP + DSP_COEF0, 15)
    coef = tuple((v & 0x3FFFF) - (1 << 18) if v & 0x20000 else v & 0x3FFFF for v in coef)
    c.fir_coef = coef
    c.fir_preset = 1 if coef == COEF_COMP else 0 if coef == COEF_PASS else 2
    sel = sdr.rd_block(RTR + RTR_DST_SEL0, 3)
    c.src_cap, c.src_fft, c.src_str = (v & 0x1F for v in sel)
    f = sdr.rd_block(FFT, 0x20 // 4)
    fctrl = f[FFT_CTRL // 4]
    c.log2n = f[FFT_LOG2N // 4] & 0xF or c.log2n
    c.out_shift = f[FFT_OUT_SHIFT // 4] & 0xF
    c.inverse = bool(fctrl & FFT_CTRL_INV)
    if not fctrl & FFT_CTRL_WIN:
        c.window = WIN_RECT
    elif c.window == WIN_RECT:
        c.window = WIN_BH4
    trc, trk = sdr.rd_block(FFT + FFT_TR_CTRL, 2)
    c.tr_mode = trc & 7
    c.tr_stop = bool(trc & 0x10)
    c.tr_k = max(1, trk & 0xFFFF)
    return c


@dataclass
class ChainStatus:
    dclk_khz: int = 0
    samples: bool = False
    frame_err: bool = False
    ddc_run: bool = False
    ovf_cic: bool = False
    ovf_fir: bool = False
    ovf_hb: bool = False
    fft_run: bool = False
    fft_sat: bool = False
    tr_n: int = 0
    tr_done: bool = False
    str_pkts: int = 0
    str_drop: int = 0


def read_status(sdr: LibreSDR) -> ChainStatus:
    s = ChainStatus()
    st, dk = sdr.rd(ADIF_BASE + ADIF_STATUS), sdr.rd(ADIF_BASE + ADIF_DCLK_KHZ)
    s.dclk_khz = dk
    s.samples = bool(st & ADIF_ST_SAMPLES)
    s.frame_err = bool(st & ADIF_ST_FRAME_ERR)
    ds = sdr.rd(DSP + DSP_STATUS)
    s.ddc_run = bool(ds & DSP_ST_RUN)
    s.ovf_cic, s.ovf_fir, s.ovf_hb = bool(ds & DSP_ST_OVF_CIC), bool(ds & DSP_ST_OVF_FIR), bool(ds & DSP_ST_OVF_HB)
    fs = sdr.rd(FFT + FFT_STATUS)
    s.fft_run, s.fft_sat = bool(fs & FFT_ST_RUN), bool(fs & FFT_ST_SAT)
    trs = sdr.rd(FFT + FFT_TR_STATUS)
    s.tr_n, s.tr_done = trs & 0xFFFF, bool(trs & 0x10000)
    pk, iqd, trd = sdr.rd_block(STR + STR_PKTS, 3)
    s.str_pkts, s.str_drop = pk, iqd + trd
    sdr.wr(ADIF_BASE + ADIF_CLEAR, 1)              # flag ADIF persistenti: cosi' riflettono l'ultimo intervallo
    return s


def apply_chain(sdr: LibreSDR, c: Chain) -> tuple[float, float]:
    """Scrive tutta la catena: AD9363 (LO, guadagno), sorgente TX, DDC, router, FFT con finestra, traccia.
    Restituisce (CG, ENBW) della finestra. Lo streaming va fermato prima e riavviato dopo."""
    if not (LO_MIN <= c.lo_hz <= LO_MAX):
        raise ValueError("LO fuori gamma AD9363 (%.0f–%.0f MHz)" % (LO_MIN / 1e6, LO_MAX / 1e6))
    if not 1 <= c.cic_r <= DSP_R_MAX:
        raise ValueError("decimazione CIC fuori gamma (1–8192)")
    if any(not -131072 <= v <= 131071 for v in c.fir_coef):
        raise ValueError("coefficienti FIR fuori gamma Q2.16 (-2,0 … +2,0)")
    sdr.set_rx_lo(int(round(c.lo_hz)))
    if c.agc:
        sdr.set_gc_mode(0, 2)
    else:
        sdr.set_gc_mode(0, 0)
        sdr.set_rx_gain(0, int(c.gain_db))
    # sorgente TX
    inc = int(round(c.tone_hz / FS_AD * 2 ** 32)) & 0xFFFFFFFF
    sdr.wr_block(ADIF_BASE + ADIF_TONE_INC, [inc, max(0, min(2047, int(c.tone_amp)))])
    ctrl = sdr.rd(ADIF_BASE + ADIF_CTRL) & ~(7 << 4)
    sdr.wr(ADIF_BASE + ADIF_CTRL, ctrl | ((c.tx_src & 7) << 4))
    # DDC
    sh, cc = cic_params(c.cic_r, c.cic_g)
    if sh < 0:
        raise ValueError("guadagno CIC troppo alto per R = %d" % c.cic_r)
    ninc = int(round(c.nco_hz / FS_AD * 2 ** 32)) & 0xFFFFFFFF
    poff = int(round((c.nco_deg % 360.0) / 360.0 * 2 ** 32)) & 0xFFFFFFFF
    sdr.wr_block(DSP + DSP_COEF0, [v & 0x3FFFF for v in c.fir_coef])
    sdr.wr_block(DSP + DSP_NCO_INC, [ninc, poff, c.cic_r - 1, sh, cc])
    sdr.wr(DSP + DSP_CTRL, (DSP_CTRL_EN if c.ddc_en else 0) | (DSP_CTRL_HB if c.hb else 0) |
           0)
    sdr.wr(DSP + DSP_APPLY, 1)
    _wait(sdr, DSP + DSP_STATUS, DSP_ST_APPLY_BUSY, "APPLY della DDC")
    # router: cattura e streaming (la sorgente FFT si applica con l'FFT)
    sdr.wr(RTR + RTR_DST_SEL0 + 4 * RTR_DST_CAPTURE, c.src_cap)
    sdr.wr(RTR + RTR_DST_SEL0 + 4 * RTR_DST_STREAM, c.src_str)
    # FFT
    n = 1 << c.log2n
    sdr.wr(FFT + FFT_CTRL, 0)
    sdr.wr(FFT + FFT_APPLY, 1)
    _wait(sdr, FFT + FFT_STATUS, FFT_ST_APPLY_BUSY, "arresto FFT")
    q, cg, enbw = window_q(c.window, n, c.kaiser_beta)
    if c.window != WIN_RECT:
        sdr.wr(FFT + FFT_WIN_ADDR, 0)
        sdr.wr_fixed(FFT + FFT_WIN_DATA, [int(v) for v in q])
    sdr.wr(FFT + FFT_TR_CTRL, (c.tr_mode & 7) | (0x10 if c.tr_stop else 0))
    sdr.wr(FFT + FFT_TR_COUNT, max(1, c.tr_k) & 0xFFFF)
    sdr.wr(RTR + RTR_DST_SEL0 + 4 * RTR_DST_FFT, c.src_fft)
    sdr.wr(FFT + FFT_LOG2N, c.log2n)
    sdr.wr(FFT + FFT_OUT_SHIFT, c.out_shift)
    sdr.wr(FFT + FFT_CTRL, FFT_CTRL_EN | (FFT_CTRL_WIN if c.window != WIN_RECT else 0) |
           (FFT_CTRL_INV if c.inverse else 0))
    sdr.wr(FFT + FFT_APPLY, 1)
    _wait(sdr, FFT + FFT_STATUS, FFT_ST_APPLY_BUSY, "APPLY dell'FFT")
    return cg, enbw


def restart_trace(sdr: LibreSDR, c: Chain) -> None:
    sdr.wr(FFT + FFT_TR_CTRL, (c.tr_mode & 7) | (0x10 if c.tr_stop else 0))
    sdr.wr(FFT + FFT_TR_COUNT, max(1, c.tr_k) & 0xFFFF)
    sdr.wr(FFT + FFT_TR_APPLY, 1)


def capture(sdr: LibreSDR, src: int, n: int) -> np.ndarray:
    """Cattura n campioni (1..8192) dalla sorgente 'src' del router; restituisce I + jQ (interi a 24 bit)."""
    n = max(1, min(8192, int(n)))
    sdr.wr(RTR + RTR_DST_SEL0 + 4 * RTR_DST_CAPTURE, src)
    sdr.wr(DSP + DSP_CAP_LEN, n)
    sdr.wr(DSP + DSP_CAP_CTRL, 1)
    _wait(sdr, DSP + DSP_CAP_STAT, 1, "cattura", timeout=5.0)
    w = np.array(sdr.rd_block(DSP_CAP_MEM, 2 * n), dtype=np.int64)
    w = ((w & 0xFFFFFF) ^ 0x800000) - 0x800000
    return (w[0::2] + 1j * w[1::2]).astype(np.complex128)


def _wait(sdr: LibreSDR, addr: int, mask: int, what: str, timeout: float = 1.0) -> None:
    t = time.perf_counter()
    while sdr.rd(addr) & mask:
        if time.perf_counter() - t > timeout:
            raise IOError("tempo scaduto in attesa di " + what)
        time.sleep(0.002)


def chain_ref_db(c: Chain, cg: float) -> float:
    return 20 * math.log10(8388608.0 * (1 << c.log2n) * cg / (1 << c.out_shift))


def trace_dbfs(plan: Plan, raw_u16: np.ndarray) -> np.ndarray:
    """Valori della traccia (1/256 dB, ordine naturale dei bin) -> dBFS centrati sulla frequenza centrale."""
    db = raw_u16.astype(np.float32) / 256.0 - plan.ref_db
    return np.fft.fftshift(db)


def fmt_hz(f: float) -> str:
    a = abs(f)
    if a >= 1e9:
        return "%.6f GHz" % (f / 1e9)
    if a >= 1e6:
        return "%.6f MHz" % (f / 1e6)
    if a >= 1e3:
        return "%.3f kHz" % (f / 1e3)
    return "%.1f Hz" % f



