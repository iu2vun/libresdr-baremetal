"""Elaborazione sul PC del flusso I/Q della LibreSDR (PL 0.5): decodifica 12+12, finestre, FFT, rivelatori,
medie delle tracce e spostamento in frequenza. Solo numpy, nessuna grafica.

Convenzione dei livelli: 0 dBFS = tono complesso con I e Q di ampiezza 2048 (fondo scala a 12 bit, |x| = 2048).
Le potenze lineari sono normalizzate a questo valore (1,0 = 0 dBFS); le tracce sono in dBFS per bin, con l'asse
delle frequenze centrato (da -fs/2 a +fs/2, bin centrale = centro banda = LO).

    iq = unpack_iq12(dati)                                  # complex64, valori interi a 12 bit
    traccia, n = spectrum(iq, 4096, "blackman-harris", detector="avg")
    f = freq_axis(4096, 30.72e6, 433.92e6)
    rbw = rbw_hz("blackman-harris", 4096, 30.72e6)
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

FULL_SCALE = 2048.0                      # ampiezza di I e Q a fondo scala (12 bit con segno)
FLOOR_DB = -200.0
NFFT_MIN, NFFT_MAX = 64, 65536
DETECTORS = ("peak", "avg", "logavg", "sample", "min")

# Finestre a somma di coseni (periodiche, adatte all'analisi spettrale): w[n] = sum_k (-1)^k a_k cos(2 pi k n / N)
_WIN_COEF = {
    "rect": (1.0,),
    "hann": (0.5, 0.5),
    "hamming": (0.54, 0.46),
    "blackman": (0.42, 0.5, 0.08),
    "blackman-harris": (0.35875, 0.48829, 0.14128, 0.01168),
    "flattop": (0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368),
}
WINDOWS = tuple(_WIN_COEF)


# ------------------------------------------------------------------ decodifica -----------------------------

def unpack_iq12(data) -> np.ndarray:
    """Pacchetto 12+12: campione k nei byte 3k..3k+2 = I[7:0], {Q[3:0], I[11:8]}, Q[11:4]. Restituisce complex64
    con valori interi con segno a 12 bit. Un eventuale resto di 1-2 byte viene scartato."""
    b = np.frombuffer(data, dtype=np.uint8)
    n = len(b) // 3
    b0, b1, b2 = b[0:3 * n:3], b[1:3 * n:3], b[2:3 * n:3]
    vi = b0.astype(np.uint16) | (b1.astype(np.uint16) << 8)       # I[11:0] nei bit 0-11, Q[3:0] nei bit 12-15
    vq = b1.astype(np.uint16) | (b2.astype(np.uint16) << 8)       # Q[11:0] nei bit 4-15
    i = (vi << 4).view(np.int16) >> 4                              # estensione del segno a 12 bit
    q = vq.view(np.int16) >> 4
    out = np.empty(n, dtype=np.complex64)
    out.real = i
    out.imag = q
    return out


def pack_iq12(i, q) -> bytes:
    """Inversa di unpack_iq12 (per prove e simulazioni); i e q interi nell'intervallo -2048..2047."""
    iu = np.asarray(i, dtype=np.int32) & 0xFFF
    qu = np.asarray(q, dtype=np.int32) & 0xFFF
    out = np.empty((len(iu), 3), dtype=np.uint8)
    out[:, 0] = iu & 0xFF
    out[:, 1] = (iu >> 8) | ((qu & 0xF) << 4)
    out[:, 2] = qu >> 4
    return out.tobytes()


# ------------------------------------------------------------------ finestre e RBW -------------------------

def make_window(name: str, n: int) -> np.ndarray:
    if name not in _WIN_COEF:
        raise ValueError("finestra sconosciuta %r (valide: %s)" % (name, ", ".join(WINDOWS)))
    k = np.arange(n, dtype=np.float64)
    w = np.zeros(n)
    for m, a in enumerate(_WIN_COEF[name]):
        w += (-1) ** m * a * np.cos(2.0 * np.pi * m * k / n)
    return w


def enbw_bins(name: str, n: int = 4096) -> float:
    """Banda equivalente di rumore della finestra, in bin."""
    w = make_window(name, n)
    return float(n * np.sum(w * w) / np.sum(w) ** 2)


def rbw_hz(name: str, nfft: int, fs: float) -> float:
    """RBW (banda equivalente di rumore) di un bin della FFT."""
    return enbw_bins(name, nfft) * fs / nfft


def nfft_for_rbw(rbw_target: float, name: str, fs: float) -> int:
    """Più piccola FFT (potenza di 2, 64..65536) con RBW <= rbw_target; se non basta, la massima."""
    need = enbw_bins(name) * fs / max(rbw_target, 1e-9)
    n = NFFT_MIN
    while n < need and n < NFFT_MAX:
        n *= 2
    return n


def freq_axis(nfft: int, fs: float, fc: float = 0.0) -> np.ndarray:
    """Frequenze dei bin (ordinate da -fs/2 a +fs/2) attorno al centro banda fc."""
    return np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / fs)) + fc


def to_db(p) -> np.ndarray:
    return np.maximum(10.0 * np.log10(np.maximum(p, 1e-30)), FLOOR_DB)


def from_db(db) -> np.ndarray:
    return 10.0 ** (np.asarray(db, dtype=np.float64) / 10.0)


# ------------------------------------------------------------------ spettro e rivelatori -------------------

def n_frames(n_samples: int, nfft: int, overlap: float = 0.5) -> int:
    hop = max(1, int(round(nfft * (1.0 - overlap))))
    return 0 if n_samples < nfft else (n_samples - nfft) // hop + 1


def spectrum(iq: np.ndarray, nfft: int, window: str = "blackman-harris", overlap: float = 0.5,
             detector: str = "avg", chunk: int = 256) -> tuple[np.ndarray, int]:
    """Spettro di un blocco di campioni complessi: FFT di finestre successive (sovrapposte di 'overlap') ridotte a
    una traccia dal rivelatore ('peak', 'avg' = media in potenza, 'logavg' = media in dB, 'sample' = ultima
    finestra, 'min'). Restituisce (traccia in dBFS per bin centrata, numero di finestre usate). Se i campioni non
    bastano a una finestra: (traccia di -200 dBFS, 0)."""
    if detector not in DETECTORS:
        raise ValueError("rivelatore sconosciuto %r (validi: %s)" % (detector, ", ".join(DETECTORS)))
    if not (NFFT_MIN <= nfft <= NFFT_MAX) or nfft & (nfft - 1):
        raise ValueError("nfft deve essere una potenza di 2 tra %d e %d" % (NFFT_MIN, NFFT_MAX))
    iq = np.asarray(iq)
    hop = max(1, int(round(nfft * (1.0 - overlap))))
    nfr = n_frames(len(iq), nfft, overlap)
    if nfr == 0:
        return np.full(nfft, FLOOR_DB), 0
    w = make_window(window, nfft).astype(np.float32)
    norm = (float(np.sum(w)) * FULL_SCALE) ** 2
    view = np.lib.stride_tricks.sliding_window_view(iq, nfft)[::hop][:nfr]
    acc = None
    for s in range(0, nfr, chunk):
        fr = view[s:s + chunk] * w
        x = np.fft.fft(fr, axis=1)
        p = (x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2) / norm
        if detector == "peak":
            r = p.max(axis=0)
            acc = r if acc is None else np.maximum(acc, r)
        elif detector == "min":
            r = p.min(axis=0)
            acc = r if acc is None else np.minimum(acc, r)
        elif detector == "avg":
            r = p.sum(axis=0)
            acc = r if acc is None else acc + r
        elif detector == "logavg":
            r = np.log10(np.maximum(p, 1e-30)).sum(axis=0)
            acc = r if acc is None else acc + r
        else:                                                      # sample: l'ultima finestra
            acc = p[-1]
    if detector == "avg":
        trace = to_db(acc / nfr)
    elif detector == "logavg":
        trace = np.maximum(10.0 * acc / nfr, FLOOR_DB)
    else:
        trace = to_db(acc)
    return np.fft.fftshift(trace), nfr


# ------------------------------------------------------------------ medie tra spazzolate -------------------

class TraceAverager:
    """Combina tracce successive (in dBFS), in potenza. Modi: 'off', 'lin' (media delle ultime n tracce),
    'exp' (media esponenziale, alfa = 1/n), 'maxhold', 'minhold'."""

    MODES = ("off", "lin", "exp", "maxhold", "minhold")

    def __init__(self, mode: str = "off", n: int = 10):
        if mode not in self.MODES:
            raise ValueError("modo sconosciuto %r" % mode)
        self.mode, self.n = mode, max(1, int(n))
        self.reset()

    def reset(self):
        self._hist: deque = deque()
        self._sum = None
        self._state = None
        self.count = 0

    def update(self, trace_db: np.ndarray) -> np.ndarray:
        p = from_db(trace_db)
        if self._state is not None and len(self._state) != len(p):
            self.reset()                                           # cambio di FFT: si riparte
        self.count += 1
        if self.mode == "off":
            return np.asarray(trace_db, dtype=np.float64)
        if self.mode == "lin":
            self._hist.append(p)
            self._sum = p.copy() if self._sum is None else self._sum + p
            if len(self._hist) > self.n:
                self._sum -= self._hist.popleft()
            self._state = self._sum
            return to_db(self._sum / len(self._hist))
        if self._state is None:
            self._state = p.copy()
        elif self.mode == "exp":
            self._state += (p - self._state) / self.n
        elif self.mode == "maxhold":
            np.maximum(self._state, p, out=self._state)
        else:
            np.minimum(self._state, p, out=self._state)
        return to_db(self._state)


# ------------------------------------------------------------------ spostamento in frequenza ---------------

class FreqShifter:
    """Porta a 0 Hz la frequenza f_shift (moltiplica per exp(-j 2 pi f_shift n / fs)) mantenendo la fase tra un
    blocco e il successivo. Equivale all'NCO+mixer che il PL 0.5 non ha più."""

    def __init__(self, fs: float, f_shift: float = 0.0):
        self.fs = float(fs)
        self.f_shift = float(f_shift)
        self.phase = 0.0

    def set_shift(self, f_shift: float):
        self.f_shift = float(f_shift)

    def reset(self):
        self.phase = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.f_shift == 0.0:
            return x
        dphi = -2.0 * math.pi * self.f_shift / self.fs
        ph = self.phase + dphi * np.arange(len(x), dtype=np.float64)
        self.phase = math.fmod(self.phase + dphi * len(x), 2.0 * math.pi)
        return (x * np.exp(1j * ph).astype(np.complex64)).astype(np.complex64)
