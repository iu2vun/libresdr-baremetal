"""Scanner 2,4 GHz (WiFi / Bluetooth) senza grafica: il LO salta a passi sulla banda 2400-2484 MHz, a ogni passo
si leggono campioni dalla catena decimata (piano scan24: 15,36 MS/s, banda piatta +-5,5 MHz) e se ne ricava lo
spettro medio e di picco; i passi vengono ricuciti in un unico spettro.

Convenzione di livello: 0 dBFS = tono complesso con I e Q di ampiezza 2048 (come nel ricevitore).
Potenza di canale = somma delle potenze dei bin / ENBW della finestra (Hann: 1,5 bin), cioe' dBFS di potenza totale."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

import rx_chain as RC

F_START, F_STOP = 2400e6, 2484e6
NFFT = 1024
ENBW = 1.5
WIFI_CH = {n: (2407e6 + 5e6 * n if n < 14 else 2484e6) for n in range(1, 15)}
WIFI_BW = 20e6
BLE_ADV = {37: 2402e6, 38: 2426e6, 39: 2480e6}
DC_MASK_HZ = 50e3


def _win():
    w = np.hanning(NFFT).astype(np.float64)
    return w, w.sum()


def spectra(iq: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """IQ (conteggi) -> (medio, picco) in dB rispetto a 0 dBFS, per bin, in ordine di frequenza crescente."""
    w, sw = _win()
    n = (len(iq) // NFFT) * NFFT
    if n < NFFT:
        raise ValueError("campioni insufficienti")
    x = (iq[:n].astype(np.complex64) * np.float32(1.0 / 2048.0)).reshape(-1, NFFT)
    p = np.abs(np.fft.fftshift(np.fft.fft(x * w.astype(np.float32), axis=1), axes=1)) ** 2 / (sw * sw)
    avg = p.mean(axis=0)
    peak = p.max(axis=0)
    return 10 * np.log10(avg + 1e-20), 10 * np.log10(peak + 1e-20)


def band_power_db(f: np.ndarray, db: np.ndarray, fc: float, bw: float) -> float:
    m = np.abs(f - fc) <= bw / 2
    if not m.any():
        return -200.0
    return float(10 * np.log10(np.sum(10 ** (db[m] / 10)) / ENBW + 1e-20))


@dataclass
class Sweep:
    f: np.ndarray                 # Hz, griglia comune
    avg: np.ndarray               # dB
    peak: np.ndarray              # dB
    t: float
    dt: float = 0.0               # durata della spazzolata
    lost: int = 0


class Scanner:
    def __init__(self, src, kind: str = "scan24", f_start: float = F_START, f_stop: float = F_STOP, dwell: float = 0.02,
                 settle: float = 0.04, log=None):
        self.src = src
        self.kind = kind
        self.f_start, self.f_stop = f_start, f_stop
        self.dwell = dwell
        self.settle = settle
        self.log = log or (lambda *a: None)
        self.plan = RC.make_plan(kind)
        self.W = 0.98 * self.plan.usable_hz
        self.step = 2 * self.W - 2 * DC_MASK_HZ
        n = int(np.ceil((f_stop - f_start) / self.step))
        self.centers = [f_start + self.W + k * self.step - 0.0 for k in range(n)]
        # le maschere sul DC si ricuciono per interpolazione: nessuna sovrapposizione tra passi
        self.df = self.plan.fs_out / NFFT
        self.fg = f_start + self.df * np.arange(int(round((f_stop - f_start) / self.df)))
        self._configured = False

    def configure(self):
        self.src.configure(self.plan)
        self._configured = True

    def sweep(self) -> Sweep:
        if not self._configured:
            self.configure()
        t0 = time.time()
        avg = np.full(len(self.fg), np.nan)
        peak = np.full(len(self.fg), np.nan)
        n = int(self.plan.fs_out * self.dwell)
        offs = (np.arange(NFFT) - NFFT // 2) * self.df
        for c in self.centers:
            self.src.retune(c, self.settle)
            iq = self.src.get_samples(n, timeout=self.dwell + 2.0, fresh=True)
            if iq is None:
                continue
            a, p = spectra(iq)
            f_abs = c + offs
            ok = (np.abs(offs) <= self.W) & (np.abs(offs) >= DC_MASK_HZ)
            idx = np.round((f_abs[ok] - self.f_start) / self.df).astype(int)
            g = (idx >= 0) & (idx < len(self.fg))
            avg[idx[g]] = a[ok][g]
            peak[idx[g]] = p[ok][g]
        for arr in (avg, peak):
            bad = np.isnan(arr)
            if bad.all():
                arr[:] = -120.0
            elif bad.any():
                arr[bad] = np.interp(self.fg[bad], self.fg[~bad], arr[~bad])
        return Sweep(self.fg, avg, peak, t0, time.time() - t0, int(self.src.status().get("lost_dgrams", 0) or 0))


@dataclass
class ScanState:
    """Accumula le spazzolate: max-hold, spettro medio mobile, occupazione dei canali WiFi e livelli BLE."""
    n_hist: int = 60
    margin_db: float = 10.0
    maxhold: np.ndarray | None = None
    mean: np.ndarray | None = None
    occ: dict = field(default_factory=lambda: {n: 0.0 for n in WIFI_CH})
    nsweeps: int = 0

    def reset_hold(self):
        self.maxhold = None

    def update(self, sw: Sweep) -> dict:
        self.nsweeps += 1
        self.maxhold = sw.peak.copy() if self.maxhold is None else np.maximum(self.maxhold, sw.peak)
        a = 1.0 / min(self.nsweeps, 8)
        lin = 10 ** (sw.avg / 10)
        self.mean = lin if self.mean is None else (1 - a) * self.mean + a * lin
        floor = float(np.percentile(sw.avg, 20))
        alpha = 1.0 / self.n_hist
        chans = {}
        for n, fc in WIFI_CH.items():
            pw = band_power_db(sw.f, sw.avg, fc, WIFI_BW)
            pk = float(np.max(sw.peak[np.abs(sw.f - fc) <= WIFI_BW / 2]))
            # canale "attivo" se i picchi dentro il canale superano il fondo di margin_db
            m = np.abs(sw.f - fc) <= WIFI_BW / 2
            act = float(np.mean(sw.peak[m] > floor + self.margin_db + 3.0) > 0.5)
            self.occ[n] += alpha * (act - self.occ[n])
            chans[n] = dict(fc=fc, power=pw, peak=pk, occ=self.occ[n])
        ble = {c: float(np.max(sw.peak[np.abs(sw.f - f) <= 1e6])) for c, f in BLE_ADV.items()}
        return dict(chans=chans, ble=ble, floor=floor, mean_db=10 * np.log10(self.mean + 1e-20))
