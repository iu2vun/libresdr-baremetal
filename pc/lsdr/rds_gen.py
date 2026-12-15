"""Generatore di una stazione FM con RDS (per le prove e per il simulatore): composito MPX con audio, pilota a 19 kHz
e sottoportante RDS a 57 kHz (BPSK bifase differenziale, 1187,5 bit/s), modulato in FM (+-75 kHz)."""
from __future__ import annotations

import numpy as np

from rds_core import OFFSETS, RDS_BITRATE, block_check

SEQ = ("A", "B", "C", "D")


def _blk(data: int, kind: str) -> list[int]:
    w = (data << 10) | block_check(data, OFFSETS[kind])
    return [(w >> (25 - i)) & 1 for i in range(26)]


def group_bits(pi: int, b: int, c: int, d: int) -> list[int]:
    return _blk(pi, "A") + _blk(b, "B") + _blk(c, "C") + _blk(d, "D")


def make_groups(pi=0x5201, ps="TORNADO ", rt="Tornado Laboratori - ricevitore TornadoSDR", pty=10, tp=True, af=(99.5, 100.0)):
    ps = (ps + " " * 8)[:8]
    rt = (rt + "\r")[:64]
    rt = rt + " " * (64 - len(rt))
    g = []
    base = (int(tp) << 10) | (pty << 5)
    for seg in range(4):
        b = (0 << 12) | base | 0x08 | seg                         # 0A, musica
        c = ((int(round((af[0] - 87.5) * 10)) & 0xFF) << 8) | (int(round((af[1] - 87.5) * 10)) & 0xFF)
        d = (ord(ps[2 * seg]) << 8) | ord(ps[2 * seg + 1])
        g.append(group_bits(pi, b, c, d))
    for seg in range(16):
        if rt[4 * seg:4 * seg + 4].strip(" ") == "" and seg > 0 and rt[:4 * seg].find("\r") >= 0:
            break
        b = (2 << 12) | base | seg                               # 2A, flag A/B = 0
        c = (ord(rt[4 * seg]) << 8) | ord(rt[4 * seg + 1])
        d = (ord(rt[4 * seg + 2]) << 8) | ord(rt[4 * seg + 3])
        g.append(group_bits(pi, b, c, d))
    return g


class RdsStation:
    """Stazione FM stereo-less (mono + pilota + RDS) a fase continua, chiamabile a blocchi con indice di campione."""

    def __init__(self, fs: float, audio_hz: float = 1000.0, audio_dev: float = 40e3, rds_dev: float = 2e3, pilot_dev: float = 6.75e3,
                 seed: int = 5, **kw):
        self.fs = float(fs)
        groups = make_groups(**kw)
        bits = [b for g in groups for b in g]
        nb = len(bits)
        diff = [0] * nb
        prev = 0
        for i, b in enumerate(bits):
            prev ^= b
            diff[i] = prev
        self.bits = np.array(diff, np.int8)
        self.audio_hz, self.audio_dev, self.rds_dev, self.pilot_dev = audio_hz, audio_dev, rds_dev, pilot_dev
        self.phase = 0.0
        self.next_i = 0

    def mpx(self, i: np.ndarray) -> np.ndarray:
        t = i / self.fs
        k = np.floor(t * RDS_BITRATE).astype(np.int64)
        half = np.floor(t * RDS_BITRATE * 2).astype(np.int64) & 1
        sym = np.where(self.bits[k % len(self.bits)] == 1, 1.0, -1.0) * np.where(half == 0, 1.0, -1.0)
        pilot = np.sin(2 * np.pi * 19e3 * t)
        rds = sym * np.sin(2 * np.pi * 57e3 * t)
        aud = np.sin(2 * np.pi * self.audio_hz * t)
        return self.audio_dev * aud + self.pilot_dev * pilot + self.rds_dev * rds          # in Hz di deviazione

    def iq(self, n: int, t0: int | None = None) -> np.ndarray:
        i0 = self.next_i if t0 is None else t0
        if t0 is not None and t0 != self.next_i:
            self.phase = 0.0
        i = np.arange(i0, i0 + n, dtype=np.int64)
        f = self.mpx(i)
        ph = self.phase + 2 * np.pi * np.cumsum(f) / self.fs
        self.phase = float(ph[-1] % (2 * np.pi))
        self.next_i = i0 + n
        return np.exp(1j * ph).astype(np.complex64)
