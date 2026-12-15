"""Mondo simulato 2,4 GHz per scanner e prove: WiFi a burst (rumore a banda 16,6 MHz) sui canali 6 e 1, burst Bluetooth LE
(GFSK 1 Mb/s, +-250 kHz) sul canale pubblicitario 38, portante a 2450 MHz e un picco di DC nel ricevitore.
Livelli in dBFS (0 dBFS = tono complesso con I e Q di ampiezza 2048)."""
from __future__ import annotations

import time

import numpy as np

import rx_chain as RC


def _burst_gate(n, fs, t0, period, duty, phase):
    t = (t0 + np.arange(n)) / fs
    return (((t + phase) % period) < duty * period).astype(np.float32)


def wifi(fc, power_dbfs, duty, period=0.008, bw=16.6e6, seed=1, phase=0.0):
    rng = np.random.default_rng(seed)
    amp = 10 ** (power_dbfs / 20)

    def fn(n, fs, t0, lo):
        off = fc - lo
        if abs(off) - bw / 2 > 0.49 * fs:
            return np.zeros(n, np.complex64)
        z = rng.standard_normal(n) + 1j * rng.standard_normal(n)
        f = np.fft.fftfreq(n, 1 / fs)
        y = np.fft.ifft(np.fft.fft(z) * (np.abs(f - off) <= bw / 2)) * (amp / np.sqrt(bw / fs))
        return (y * _burst_gate(n, fs, t0, period, duty, phase)).astype(np.complex64)
    return fn


def ble(fc, power_dbfs, duty=0.03, period=0.02, dev=250e3, seed=2):
    rng = np.random.default_rng(seed)
    amp = 10 ** (power_dbfs / 20)

    def fn(n, fs, t0, lo):
        off = fc - lo
        if abs(off) > 0.45 * fs:
            return np.zeros(n, np.complex64)
        i = t0 + np.arange(n)
        nb = int(n * 1e6 / fs) + 2
        bits = rng.integers(0, 2, nb) * 2 - 1
        b = bits[(np.arange(n) * 1e6 / fs).astype(int)]
        ph = 2 * np.pi * np.cumsum(dev * b) / fs + 2 * np.pi * off * i / fs
        return (amp * np.exp(1j * ph) * _burst_gate(n, fs, t0, period, duty, 0.003)).astype(np.complex64)
    return fn


def build_sim(kind: str = "scan24", noise_dbfs: float = -85.0, dc: float = 0.003):
    world = [(2437e6, "custom", wifi(2437e6, -42.0, 0.30, seed=1)),
             (2412e6, "custom", wifi(2412e6, -52.0, 0.10, period=0.011, seed=3, phase=0.002)),
             (2426e6, "custom", ble(2426e6, -48.0)),
             (2450e6, "tone", dict(amp=10 ** (-55 / 20)))]

    class Sim(RC.SimRxSource):
        def get_samples(self, n, timeout=2.0, fresh=False):
            x = super().get_samples(n, timeout, fresh) * np.float32(2048.0) + np.complex64(dc * 2048.0)
            time.sleep(min(n / self.fs, 1.0))
            return x.astype(np.complex64)

        def status(self):
            return {}

        def close(self):
            pass

    return Sim(world, noise_dbfs=noise_dbfs, lo_hz=2437e6)
