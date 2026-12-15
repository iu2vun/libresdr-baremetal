"""Motore dell'analizzatore di spettro LibreSDR (PL 0.5), senza grafica: parametri, piano della FFT, sorgenti
(scheda reale e simulata), spazzolata, marcatori, formati. Tutta l'elaborazione e' sul PC (dsp_pc, numpy).

Centro banda = LO dell'AD9363: la FFT copre da LO - fs/2 a LO + fs/2; span e centro mostrati sono un ritaglio."""
from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, fields

import numpy as np

import dsp_pc as D

LO_MIN, LO_MAX = 70e6, 6e9
RATES = (15.36e6, 20e6, 30.72e6, 38.4e6)
NDIV_X, NDIV_Y = 10, 8
MAX_NEED = 1 << 21                                   # campioni al massimo per una spazzolata
DEFAULT_FS = 30.72e6


# ------------------------------------------------------------------ formati --------------------------------

def fmt_hz(v: float, digits: int = 6) -> str:
    a = abs(v)
    if a >= 1e9:
        return "%.*f GHz" % (digits, v / 1e9)
    if a >= 1e6:
        return "%.*f MHz" % (digits, v / 1e6)
    if a >= 1e3:
        return "%.*f kHz" % (max(digits - 3, 1), v / 1e3)
    return "%.0f Hz" % v


def fmt_hz_short(v: float) -> str:
    a = abs(v)
    for scale, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if a >= scale:
            s = ("%.4f" % (v / scale)).rstrip("0").rstrip(".")
            return s + unit
    return ("%.1f" % v).rstrip("0").rstrip(".") + ("" if v else "0")


_UNITS = {"": None, "hz": 1.0, "k": 1e3, "khz": 1e3, "m": 1e6, "mhz": 1e6, "g": 1e9, "ghz": 1e9}


def parse_freq(text: str, default_unit: float = 1e6) -> float:
    """'433.92', '433,92 MHz', '2.4g', '100k', '1e6' -> Hz. Senza unita' vale default_unit (di solito 1e6)."""
    m = re.match(r"^\s*([+-]?\d+(?:[.,]\d*)?(?:e[+-]?\d+)?)\s*([a-zA-Z]*)\s*$", text)
    if not m:
        raise ValueError("valore non valido: %r" % text)
    num = float(m.group(1).replace(",", "."))
    unit = m.group(2).lower()
    if unit not in _UNITS:
        raise ValueError("unita' sconosciuta: %r (usare Hz, kHz, MHz, GHz)" % m.group(2))
    return num * (_UNITS[unit] or default_unit)


def parse_db(text: str) -> float:
    m = re.match(r"^\s*([+-]?\d+(?:[.,]\d*)?)\s*(?:dB|dBFS)?\s*$", text, re.I)
    if not m:
        raise ValueError("valore non valido: %r" % text)
    return float(m.group(1).replace(",", "."))


# ------------------------------------------------------------------ parametri e piano ----------------------

@dataclass
class Params:
    center: float = 433.92e6
    span: float = 24.576e6
    rbw: float = 0.0                       # 0 = automatica
    window: str = "blackman-harris"
    detector: str = "avg"
    avg_mode: str = "off"
    avg_n: int = 10
    ref_db: float = 0.0
    scale_db: float = 10.0
    agc: bool = False
    gain_db: int = 30
    rate: float = DEFAULT_FS

    def clamped(self, fs: float | None = None) -> "Params":
        fs = fs or self.rate
        p = Params(**asdict(self))
        p.center = float(min(max(p.center, LO_MIN), LO_MAX))
        p.span = float(min(max(p.span, 1e3), fs))
        p.rbw = float(max(p.rbw, 0.0))
        if p.window not in D.WINDOWS:
            p.window = "blackman-harris"
        if p.detector not in D.DETECTORS:
            p.detector = "avg"
        if p.avg_mode not in D.TraceAverager.MODES:
            p.avg_mode = "off"
        p.avg_n = int(min(max(p.avg_n, 1), 1000))
        p.scale_db = float(min(max(p.scale_db, 0.5), 20.0))
        p.gain_db = int(min(max(p.gain_db, 0), 73))
        return p

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Params":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names}).clamped()


@dataclass(frozen=True)
class Plan:
    nfft: int
    rbw: float
    rbw_auto: bool
    frames: int
    need: int
    k0: int
    k1: int
    df: float


def make_plan(p: Params, fs: float) -> Plan:
    span = min(p.span, fs)
    auto = p.rbw <= 0
    target = span / 300.0 if auto else p.rbw
    nfft = max(256, D.nfft_for_rbw(target, p.window, fs))
    hop = nfft // 2
    frames = 8 if nfft <= 8192 else 4 if nfft <= 32768 else 3
    need = nfft + hop * (frames - 1)
    if need > MAX_NEED:
        frames = max(1, (MAX_NEED - nfft) // hop + 1)
        need = nfft + hop * (frames - 1)
    df = fs / nfft
    half = span / 2.0 / df
    k0 = max(0, int(math.floor(nfft / 2 - half)))
    k1 = min(nfft, int(math.ceil(nfft / 2 + half)) + 1)
    return Plan(nfft, D.rbw_hz(p.window, nfft, fs), auto, frames, need, k0, k1, df)


@dataclass
class Sweep:
    f: np.ndarray                          # frequenze assolute dei bin (Hz)
    y: np.ndarray                          # dBFS per bin
    plan: Plan
    n_frames: int
    clip: float                            # frazione di campioni a fondo scala
    rms_dbfs: float
    t: float
    count: int = 0                         # tracce combinate dalla media


class Analyzer:
    """Una spazzolata = campioni dalla sorgente -> FFT/rivelatore -> media tra tracce."""

    def __init__(self, source):
        self.src = source
        self._key = None
        self._avg = D.TraceAverager("off", 1)

    def reset(self):
        self._key = None

    def sweep(self, p: Params, timeout: float = 2.0) -> Sweep | None:
        fs = float(self.src.fs)
        p = p.clamped(fs)
        plan = make_plan(p, fs)
        key = (plan.nfft, plan.k0, plan.k1, p.window, p.detector, p.avg_mode, p.avg_n, p.center, fs)
        if key != self._key:
            self._avg = D.TraceAverager(p.avg_mode, p.avg_n)
            self._key = key
        iq = self.src.get_samples(plan.need, timeout, fresh=p.avg_mode in ("lin", "exp"))
        if iq is None:
            return None
        trace, nfr = D.spectrum(iq, plan.nfft, p.window, 0.5, p.detector)
        y = self._avg.update(trace[plan.k0:plan.k1])
        f = (np.arange(plan.k0, plan.k1) - plan.nfft // 2) * plan.df + p.center
        clip = float(np.mean((np.abs(iq.real) >= 2047) | (np.abs(iq.imag) >= 2047)))
        rms = float(np.sqrt(np.mean(np.abs(iq) ** 2)))
        return Sweep(f, y, plan, nfr, clip, float(20 * np.log10(max(rms, 1e-9) / D.FULL_SCALE / math.sqrt(2))),
                     time.time(), self._avg.count)


# ------------------------------------------------------------------ marcatori e riduzione ------------------

def peak_index(y: np.ndarray, lo: int = 0, hi: int | None = None) -> int:
    hi = len(y) if hi is None else hi
    return lo + int(np.argmax(y[lo:hi])) if hi > lo else 0


def next_peak(y: np.ndarray, idx: int, direction: int, min_drop_db: float = 3.0) -> int | None:
    """Prossimo massimo locale a destra (direction > 0) o a sinistra di idx, che emerga di almeno min_drop_db
    dalla traccia tra i due (serve a saltare di picco in picco col marcatore). None se non ce ne sono."""
    n = len(y)
    step = 1 if direction > 0 else -1
    i = idx + step
    while 0 < i < n - 1:
        if y[i] >= y[i - 1] and y[i] >= y[i + 1]:
            lo = y[min(idx, i):max(idx, i) + 1].min()
            if y[i] - lo >= min_drop_db:
                return i
        i += step
    return None


def reduce_for_display(f: np.ndarray, y: np.ndarray, npix: int) -> tuple[np.ndarray, np.ndarray]:
    """Riduce a circa npix punti tenendo il massimo di ogni gruppo (nessun picco va perso)."""
    n = len(y)
    g = max(1, n // max(npix, 1))
    if g <= 1:
        return f, y
    m = (n // g) * g
    yy = y[:m].reshape(-1, g).max(axis=1)
    ff = f[:m].reshape(-1, g).mean(axis=1)
    if m < n:
        yy = np.append(yy, y[m:].max())
        ff = np.append(ff, f[m:].mean())
    return ff, yy


def save_csv(path: str, sw: Sweep, p: Params) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("# LibreSDR analizzatore: centro %.0f Hz, span %.0f Hz, RBW %.2f Hz, finestra %s, rivelatore %s, media %s %d\n" %
                 (p.center, p.span, sw.plan.rbw, p.window, p.detector, p.avg_mode, p.avg_n))
        fh.write("# livelli in dBFS (0 dBFS = tono complesso con I e Q di ampiezza 2048)\n")
        fh.write("frequenza_Hz,livello_dBFS\n")
        for fr, lv in zip(sw.f, sw.y):
            fh.write("%.3f,%.3f\n" % (fr, lv))


# ------------------------------------------------------------------ sorgenti -------------------------------

class SimSource:
    """Sorgente simulata: toni assoluti (frequenza, dBFS) + rumore bianco + riga della continua al centro."""

    def __init__(self, fs: float = DEFAULT_FS, signals=None, realtime: bool = True, seed: int = 1):
        self.fs = float(fs)
        self.center = 433.92e6
        self.signals = list(signals) if signals is not None else [
            (433.92e6, -30.0), (433.50e6, -52.0), (434.80e6, -61.0), (436.0e6, -45.0), (440.0e6, -70.0)]
        self.noise_sigma = 1.0
        self.dc_dbfs = -72.0
        self.gain_db = 30
        self.agc = False
        self.realtime = realtime
        self._n = 0
        self._rng = np.random.default_rng(seed)
        self.log = lambda *a: None

    def start(self): pass

    def close(self): pass

    def set_center(self, hz: float):
        self.center = float(hz)

    def set_gain(self, agc: bool, db: int):
        self.agc, self.gain_db = bool(agc), int(db)

    def set_rate(self, hz: float):
        self.fs = float(hz)

    def flush(self, settle: float = 0.0): pass

    def status(self) -> dict:
        return {"sim": True, "fs": self.fs}

    def get_samples(self, n: int, timeout: float = 2.0, fresh: bool = False):
        k = np.arange(self._n, self._n + n, dtype=np.float64)
        self._n += n
        g = 10 ** ((self.gain_db - 30) / 20)
        x = np.zeros(n, dtype=np.complex128)
        for f, db in self.signals:
            off = f - self.center
            if abs(off) < self.fs / 2:
                x += g * D.FULL_SCALE * 10 ** (db / 20) * np.exp(2j * np.pi * (off / self.fs) * k + 1.3j)
        x += g * D.FULL_SCALE * 10 ** (self.dc_dbfs / 20)
        x += self.noise_sigma * (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n))
        out = np.empty(n, dtype=np.complex64)
        out.real = np.clip(np.rint(x.real), -2048, 2047)
        out.imag = np.clip(np.rint(x.imag), -2048, 2047)
        if self.realtime:
            time.sleep(min(n / self.fs, 0.03))
        return out


class BoardSource:
    """Sorgente reale: LibreSDR + streaming I/Q 12+12 su UDP (sorgente 1, RX grezzo). Un thread riceve i
    pacchetti e ne tiene i byte grezzi; si decodifica solo quanto serve a ogni spazzolata. La continuita' si
    controlla con il contatore di campioni (ts) dei pacchetti del PL."""

    def __init__(self, sdr, rx, log=None):
        self.sdr, self.rx = sdr, rx
        self.log = log or (lambda *a: None)
        self.fs = DEFAULT_FS
        self._lock = threading.Lock()
        self._cmd = threading.Lock()
        self._q: deque = deque()
        self._tot = 0
        self._consumed = -1
        self._discard_until = 0.0
        self._run = False
        self._th = None
        self.bytes = 0
        self.t0 = time.time()
        self.errors = 0

    @classmethod
    def connect(cls, ip: str, rate: float = DEFAULT_FS, log=None):
        import lsdr_net
        lsdr_net.unpack_iq12 = D.unpack_iq12                 # decodifica piu' veloce
        sdr = lsdr_net.LibreSDR(ip)
        st = sdr.ad_status()
        if not st["ready"]:
            (log or print)("AD9363 non inizializzato: init e taratura (qualche secondo)...")
            sdr.ad_init()
            sdr.set_rate(int(rate))
            sdr.tune()
            st = sdr.ad_status()
        elif abs(st["rx_fs_hz"] - rate) > 1000:
            (log or print)("frequenza di campionamento %.3f -> %.3f MS/s" % (st["rx_fs_hz"] / 1e6, rate / 1e6))
            sdr.set_rate(int(rate))
            sdr.tune()
            st = sdr.ad_status()
        rx = lsdr_net.StreamRx(decode=False, raw=True)
        src = cls(sdr, rx, log)
        src.fs = float(st["rx_fs_hz"])
        src.info = st
        return src

    # --- comandi alla scheda (serializzati) ---
    def _c(self, fn, *a):
        with self._cmd:
            return fn(*a)

    def set_center(self, hz: float):
        self._c(self.sdr.set_rx_lo, int(hz))
        self.flush(0.12)

    agc_mode = 2          # modo AGC dell'AD9363 quando agc=True: 1 rapido, 2 lento, 3 ibrido (0 = manuale)

    def set_gain(self, agc: bool, db: int):
        if agc:
            self._c(self.sdr.set_gc_mode, 0, self.agc_mode if self.agc_mode in (1, 2, 3) else 2)
        else:
            self._c(self.sdr.set_gc_mode, 0, 0)
            self._c(self.sdr.set_rx_gain, 0, int(db))
        self.flush(0.05)

    def set_rate(self, hz: float):
        self._stream(False)
        self._c(self.sdr.set_rate, int(hz))
        self._c(self.sdr.tune)
        self.fs = float(self._c(self.sdr.ad_status)["rx_fs_hz"])
        self._stream(True)

    def ad_status(self) -> dict:
        return self._c(self.sdr.ad_status)

    def status(self) -> dict:
        dt = max(time.time() - self.t0, 1e-3)
        return {"MB/s": self.bytes / dt / 1e6, "lost_dgrams": self.rx.lost_dgrams, "seq_err": self.rx.parser.seq_err,
                "gap_err": self.rx.parser.gap_err, "fs": self.fs}

    # --- flusso ---
    def _stream(self, on: bool):
        import lsdr_net
        if on:
            self.rx.restart()
            self._c(self.sdr.stream_start, self.rx.port, lsdr_net.SRC_RX1, lsdr_net.IQ_12, 11, 10, True, 0)
            self.flush(0.0)
        else:
            try:
                self._c(self.sdr.stream_stop)
            except Exception as e:                                  # noqa: BLE001
                self.log("stop streaming: %s" % e)

    def start(self):
        self._run = True
        self._stream(True)
        self.t0, self.bytes = time.time(), 0
        self._th = threading.Thread(target=self._reader, daemon=True)
        self._th.start()

    def close(self):
        self._run = False
        if self._th:
            self._th.join(1.0)
        self._stream(False)
        try:
            self.rx.close()
            self.sdr.close()
        except Exception:                                           # noqa: BLE001
            pass

    def flush(self, settle: float = 0.0):
        with self._lock:
            self._q.clear()
            self._tot = 0
            self._consumed = -1
            self._discard_until = time.time() + settle

    def _reader(self):
        import lsdr_net
        while self._run:
            try:
                pk = self.rx.poll(0.02)
            except IOError as e:
                self.errors += 1
                self.rx.parser.reset()
                self.log("flusso non allineato (%s): riaggancio" % e)
                continue
            except OSError:
                time.sleep(0.05)
                continue
            if not pk:
                continue
            now = time.time()
            with self._lock:
                for p in pk:
                    if p["type"] != lsdr_net.PKT_IQ or now < self._discard_until:
                        continue
                    raw = p["raw"][:p["nsmp"] * 3]
                    self._q.append((p["ts"], p["nsmp"], raw))
                    self._tot += p["nsmp"]
                    self.bytes += len(raw)
                while self._tot > MAX_NEED + (1 << 18) and self._q:
                    self._tot -= self._q.popleft()[1]

    def get_samples(self, n: int, timeout: float = 2.0, fresh: bool = False):
        end = time.time() + timeout
        while time.time() < end and self._run:
            with self._lock:
                pk = list(self._q)
                consumed = self._consumed
            run, tot = [], 0
            for ts, ns, raw in reversed(pk):
                if fresh and ts < consumed:
                    break
                if run and ts + ns != run[-1][0]:
                    break
                run.append((ts, ns, raw))
                tot += ns
                if tot >= n:
                    break
            if tot >= n:
                run.reverse()
                iq = D.unpack_iq12(b"".join(r[2] for r in run))
                with self._lock:
                    self._consumed = run[-1][0] + run[-1][1]
                return iq[-n:]
            time.sleep(0.004)
        return None
