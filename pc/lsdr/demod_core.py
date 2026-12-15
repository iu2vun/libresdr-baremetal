"""Nucleo di demodulazione analogica (AM, NFM, WFM mono, USB, LSB, CW) per il flusso I/Q del LibreSDR. Senza grafica.
Tutti i filtri hanno stato: l'audio e' continuo da un blocco all'altro, qualunque sia la dimensione dei blocchi.

Convenzione di livello: ingresso complesso normalizzato a fondo scala = 1 (0 dBFS = tono complesso |z| = 1, cioe'
I e Q di ampiezza 2048 sul flusso a 12 bit); l'S-meter e lo squelch sono in dBFS della sola banda del canale.
Catena:  mixer NCO (offset del canale) -> decimatori a stadi -> filtro fine del canale -> demodulatore -> audio 48 kHz.
Ingresso consigliato: tap 6 dello streaming con fs multiplo di 48 kHz (es. 30,72 MS/s / (2R)), cosi' la decimazione
e' intera; con altri rapporti un convertitore lineare porta l'audio a 48 kHz esatti."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from scipy import signal as sg

AUDIO_FS = 48000.0
MODES = ("am", "nfm", "wfm", "usb", "lsb", "cw")
DEFAULT_BW = {"am": 9000.0, "nfm": 12500.0, "wfm": 180000.0, "usb": 2400.0, "lsb": 2400.0, "cw": 500.0}
WFM_FS = 240e3


@dataclass
class DemodConfig:
    mode: str = "am"
    offset_hz: float = 0.0            # frequenza del canale rispetto al centro del flusso (portante per AM/FM/CW)
    bw_hz: float = 0.0                # larghezza del canale; 0 = predefinita del modo
    squelch_db: float | None = None   # soglia in dBFS della potenza di canale; None = spento
    deemph_us: float = 50.0           # WFM: 50 (Europa) o 75
    volume: float = 1.0
    agc: bool = True                  # SSB/CW: controllo automatico di guadagno
    cw_tone_hz: float = 700.0

    def bandwidth(self) -> float:
        return self.bw_hz if self.bw_hz > 0 else DEFAULT_BW[self.mode]


def ntaps(trans_hz: float, fs: float, att_db: float = 70.0) -> int:
    n = int(math.ceil((att_db - 8.0) / (2.285 * 2 * math.pi * max(trans_hz, 1.0) / fs))) + 1
    return n | 1


def lowpass(cutoff: float, trans: float, fs: float) -> np.ndarray:
    return sg.firwin(ntaps(trans, fs), cutoff, fs=fs, window=("kaiser", 7.0))


def complex_bandpass(f_lo: float, f_hi: float, trans: float, fs: float) -> np.ndarray:
    """Passa-banda complesso f_lo..f_hi (anche negativi): un passa-basso traslato, risposta solo da un lato."""
    half, center = (f_hi - f_lo) / 2.0, (f_hi + f_lo) / 2.0
    h = sg.firwin(ntaps(trans, fs), half, fs=fs, window=("kaiser", 7.0))
    n = np.arange(len(h)) - (len(h) - 1) / 2.0
    return h * np.exp(2j * np.pi * center * n / fs)


def _factors(m: int) -> list[int]:
    f, p = [], 2
    while m > 1:
        while m % p == 0:
            f.append(p)
            m //= p
        p += 1
    out, cur = [], 1
    for x in sorted(f):
        if cur * x <= 8:
            cur *= x
        else:
            out.append(cur)
            cur = x
    if cur > 1:
        out.append(cur)
    return out


# ------------------------------------------------------------------ blocchi con stato ----------------------

class Nco:
    """Sposta il canale a offset f in banda base, con fase continua tra i blocchi."""

    def __init__(self, fs: float):
        self.fs, self.ph = float(fs), 0.0

    def mix(self, x: np.ndarray, f: float) -> np.ndarray:
        if f == 0.0:
            return x
        w = 2 * np.pi * f / self.fs
        k = np.arange(len(x))
        y = x * np.exp(-1j * (self.ph + w * k))
        self.ph = (self.ph + w * len(x)) % (2 * np.pi)
        return y


class Decimator:
    """Filtro FIR + decimazione per M, a fasi (upfirdn), con stato: dava lo stesso risultato per qualsiasi
    suddivisione in blocchi. Uscita y[n] = sum h[k] x[nM-k], campioni agli indici globali multipli di M."""

    def __init__(self, h, M: int):
        self.h, self.M = np.asarray(h), int(M)
        L = len(self.h)
        self.T = -(-(L - 1) // self.M) * self.M if L > 1 else 0
        self.hist = np.zeros(self.T, np.complex128)
        self.pend = np.zeros(0, np.complex128)

    def process(self, x) -> np.ndarray:
        data = np.concatenate([self.pend, np.asarray(x, np.complex128)])
        n = len(data) // self.M * self.M
        if n == 0:
            self.pend = data
            return np.zeros(0, np.complex128)
        new, self.pend = data[:n], data[n:]
        xt = np.concatenate([self.hist, new])
        y = sg.upfirdn(self.h, xt, 1, self.M)
        m0 = self.T // self.M
        self.hist = xt[-self.T:] if self.T else xt[:0]
        return y[m0:m0 + n // self.M]


class Fir:
    """FIR senza decimazione con stato (lfilter); taps reali o complessi."""

    def __init__(self, h):
        self.h = np.asarray(h)
        self.zi = np.zeros(len(self.h) - 1, np.complex128)

    def process(self, x) -> np.ndarray:
        y, self.zi = sg.lfilter(self.h, [1.0], np.asarray(x, np.complex128), zi=self.zi)
        return y


class Sos:
    def __init__(self, sos):
        self.sos = sos
        self.zi = np.zeros((sos.shape[0], 2))

    def process(self, x) -> np.ndarray:
        y, self.zi = sg.sosfilt(self.sos, np.asarray(x, np.float64), zi=self.zi)
        return y


class RateConv:
    """Porta l'audio da fs_in a fs_out con interpolazione lineare a fase continua."""

    def __init__(self, fs_in: float, fs_out: float):
        self.step = fs_in / fs_out
        self.buf, self.t = np.zeros(1), 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if abs(self.step - 1.0) < 1e-12:
            return np.asarray(x, np.float64)
        buf = np.concatenate([self.buf, x])
        n = len(buf)
        idx = np.arange(self.t, n - 1, self.step)
        if len(idx) == 0:
            self.buf = buf
            return np.zeros(0)
        i0 = idx.astype(np.int64)
        fr = idx - i0
        y = buf[i0] * (1 - fr) + buf[i0 + 1] * fr
        self.t = idx[-1] + self.step - (n - 1)
        self.buf = buf[-1:]
        return y


class BlockAgc:
    """AGC a blocchi: attacco rapido, rilascio lento, guadagno interpolato dentro il blocco (niente scatti)."""

    def __init__(self, target=0.25, attack=0.01, decay=0.6, max_gain=3e4):
        self.target, self.attack, self.decay, self.max_gain = target, attack, decay, max_gain
        self.level, self.gain = 1e-4, 1.0

    def process(self, x: np.ndarray, fs: float) -> np.ndarray:
        if len(x) == 0:
            return x
        r = float(np.sqrt(np.mean(x * x))) + 1e-12
        dt = len(x) / fs
        tau = self.attack if r > self.level else self.decay
        self.level += (1 - math.exp(-dt / tau)) * (r - self.level)
        g1 = min(self.target / max(self.level, 1e-9), self.max_gain)
        g = np.linspace(self.gain, g1, len(x), endpoint=False)
        self.gain = g1
        return x * g


# ------------------------------------------------------------------ demodulatore ---------------------------

class Demodulator:
    def __init__(self, fs_in: float, cfg: DemodConfig | None = None):
        self.fs_in = float(fs_in)
        self.nco = Nco(self.fs_in)
        self.set_config(cfg or DemodConfig())

    def set_config(self, cfg: DemodConfig):
        if cfg.mode not in MODES:
            raise ValueError("modo sconosciuto %r (validi: %s)" % (cfg.mode, ", ".join(MODES)))
        self.cfg = cfg
        mode, bw = cfg.mode, cfg.bandwidth()
        target = WFM_FS if mode == "wfm" else AUDIO_FS
        if self.fs_in < target * 0.999:
            raise ValueError("fs d'ingresso %.0f Hz troppo bassa per %s (minimo %.0f Hz)" % (self.fs_in, mode, target))
        M = max(1, int(self.fs_in // (target * 0.999)))
        self.M = M
        self.fs_ch = self.fs_in / M
        self.stages: list[Decimator] = []
        fs = self.fs_in
        for m in _factors(M):
            fo = fs / m
            self.stages.append(Decimator(lowpass(0.4 * fo, 0.2 * fo, fs), m))
            fs = fo
        fc = self.fs_ch
        if mode in ("usb", "lsb", "cw"):
            if mode == "cw":
                lo, hi = cfg.cw_tone_hz - bw / 2, cfg.cw_tone_hz + bw / 2
            else:
                lo, hi = 300.0, 300.0 + bw
            if mode == "lsb":
                lo, hi = -hi, -lo
            self.fine = Fir(complex_bandpass(lo, hi, max(bw * 0.12, 60.0), fc))
        elif mode == "wfm":
            self.fine = Fir(lowpass(bw / 2, max(0.1 * fc, 10e3), fc))
        else:
            self.fine = Fir(lowpass(bw / 2, max(bw * 0.2, 500.0), fc))
        self.prev = 0j
        self.p_env = math.exp(-1.0 / (0.08 * fc))                        # portante AM: costante di tempo ~ 80 ms
        self.env_zi = None
        if mode == "am":
            self.a_lp = Sos(sg.butter(4, min(bw / 2, 0.45 * AUDIO_FS), fs=fc, output="sos"))
        elif mode == "nfm":
            self.a_lp = Sos(sg.butter(4, [300.0, min(3000.0, bw / 2)], btype="band", fs=fc, output="sos"))
        elif mode == "wfm":
            self.a_lp = Sos(sg.butter(6, 15e3, fs=fc, output="sos"))
            a = math.exp(-1.0 / (cfg.deemph_us * 1e-6 * fc))
            self.deemph = Sos(np.array([[1 - a, 0, 0, 1, -a, 0]], float))
        else:
            self.a_lp = None
        self.agc = BlockAgc()
        self.rc = RateConv(fc, AUDIO_FS)
        self.sq_open, self.sq_hang = cfg.squelch_db is None, 0.0

    def process(self, iq: np.ndarray) -> tuple[np.ndarray, dict]:
        """iq: complesso normalizzato a fondo scala = 1. Restituisce (audio float32 a 48 kHz, info)."""
        cfg = self.cfg
        # CW: la portante viene portata a +tono (BFO), dove sta il filtro stretto
        z = self.nco.mix(np.asarray(iq, np.complex128), cfg.offset_hz - (cfg.cw_tone_hz if cfg.mode == "cw" else 0.0))
        for s in self.stages:
            z = s.process(z)
        z = self.fine.process(z)
        if len(z) == 0:
            return np.zeros(0, np.float32), {"s_dbfs": -200.0, "squelch_open": self.sq_open, "fs_ch": self.fs_ch}
        pwr = float(np.mean(z.real ** 2 + z.imag ** 2))
        s_db = 10 * math.log10(max(pwr, 1e-20))
        fc = self.fs_ch
        if cfg.mode == "am":
            env = np.abs(z)
            if self.env_zi is None:
                self.env_zi = np.array([self.p_env * float(env.mean())])
            c, self.env_zi = sg.lfilter([1 - self.p_env], [1.0, -self.p_env], env, zi=self.env_zi)
            a = env / np.maximum(c, 1e-9) - 1.0
            a = self.a_lp.process(a) * 0.7
            if cfg.agc:
                a = self.agc.process(a, fc)
        elif cfg.mode in ("nfm", "wfm"):
            zz = np.concatenate([[self.prev], z])
            self.prev = z[-1]
            d = np.angle(zz[1:] * np.conj(zz[:-1])) * (fc / (2 * np.pi))
            if cfg.mode == "nfm":
                a = self.a_lp.process(d / 5e3) * 0.8
                if cfg.agc:
                    a = self.agc.process(a, fc)
            else:
                a = self.deemph.process(self.a_lp.process(d / 75e3)) * 0.8
        else:
            a = 2.0 * z.real
            if cfg.agc:
                a = self.agc.process(a, fc)
        a = self.rc.process(a)
        # squelch
        dt = len(z) / fc
        if cfg.squelch_db is not None:
            if s_db > cfg.squelch_db + (0.0 if self.sq_open else 2.0):
                self.sq_open, self.sq_hang = True, 0.15
            else:
                self.sq_hang -= dt
                if self.sq_hang <= 0:
                    self.sq_open = False
            if not self.sq_open:
                a = np.zeros_like(a)
        out = np.clip(a * cfg.volume, -1.0, 1.0).astype(np.float32)
        return out, {"s_dbfs": s_db, "squelch_open": self.sq_open, "fs_ch": fc}
