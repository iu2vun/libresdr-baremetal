"""Comando del blocco TX del PL (pagina TXD0, 0x06000): DUC con FIR di compensazione, semibanda x2, CIC a
interpolazione x R, NCO. Il campione esce dal DAC con la sorgente TX 4 dell'ADIF.

    from tx_engine import DucConfig, apply_duc
    apply_duc(sdr, DucConfig(src="noise", R=16, nco_hz=100e3))
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np

from lsdr_net import LibreSDR

FS_AD = 30_720_000
TXD = 0x6000
TX_CTRL, TX_APPLY, TX_STATUS, TX_UNDERRUNS = 0x00C, 0x010, 0x014, 0x018
TX_NCO_INC, TX_NCO_POFF, TX_CIC_RM1, TX_CIC_SH, TX_CIC_C, TX_CONST, TX_COEF = 0x020, 0x024, 0x028, 0x02C, 0x030, 0x034, 0x080
ADIF_BASE, ADIF_CTRL = 0x1000, 0x004
ADIF_SRC_DUC = 4
SOURCES = {"const": 0, "noise": 1, "ddr": 2}
NTAPS = 15
NST = 5


def cic_cfg(R: int, g: int = 0) -> tuple[int, int, int]:
    """(R-1, sh, C) del CIC a interpolazione: guadagno R^4 riportato a 1 (g = guadagno in potenze di 2)."""
    gt = R ** (NST - 1)
    ceil_l = (gt - 1).bit_length() if gt > 1 else 0
    return R - 1, ceil_l - g, min(((1 << (ceil_l + 17)) + gt // 2) // gt, (1 << 18) - 1)


def cic_droop(f_cic: np.ndarray, R: int) -> np.ndarray:
    """Modulo della risposta del CIC (normalizzata a 1 in continua) alla frequenza f_cic (cicli per campione
    d'ingresso del CIC)."""
    if R == 1:
        return np.ones_like(f_cic)
    num = np.sin(np.pi * f_cic)
    den = R * np.sin(np.pi * f_cic / R)
    with np.errstate(invalid="ignore", divide="ignore"):
        h = np.where(np.abs(den) < 1e-12, 1.0, num / den)
    return np.abs(h) ** NST


def design_comp(R: int, hb: bool, fp: float | None = None, gain: float = 1.0) -> list[int]:
    """FIR a 15 prese simmetrico (Q2.16) che compensa la caduta del CIC nella banda 0..fp (frequenza normalizzata
    alla frequenza d'ingresso del FIR); con la semibanda il CIC lavora al doppio. 'gain' = guadagno digitale."""
    if R == 1:
        return [int(round(gain * 65536))] + [0] * (NTAPS - 1)
    if fp is None:
        fp = 0.4 if hb else 0.25      # senza semibanda la banda utile e' limitata dalle immagini del CIC
    hh = (NTAPS - 1) // 2
    f = np.linspace(0, 0.5, 2001)
    d = cic_droop(f / 2 if hb else f, R)
    des = np.where(f <= fp, 1.0 / d, 1.0 / cic_droop(np.array([fp / 2 if hb else fp]), R)[0])
    w = np.where(f <= fp, 1.0, 0.02)
    a = np.column_stack([np.ones_like(f)] + [2 * np.cos(2 * np.pi * f * k) for k in range(1, hh + 1)])
    sol = np.linalg.lstsq(a * w[:, None], des * w, rcond=None)[0]
    taps = np.concatenate([sol[:0:-1], sol]) * gain
    # il FIR e' davanti alla delay line (forma trasposta): ordine c[0]..c[14] = taps
    c = [int(round(t * 65536)) for t in taps]
    return [max(-131072, min(131071, v)) for v in c]


@dataclass
class DucConfig:
    src: str = "const"            # "const", "noise", "ddr"
    const_i: int = 16384          # sorgente costante, 16 bit con segno (16384 = -6 dBFS)
    const_q: int = 0
    noise_shift: int = 4          # rumore: ampiezza 2^(23 - n) su 24 bit
    hb: bool = True
    R: int = 16
    g: int = 0
    nco_hz: float = 0.0           # spostamento in frequenza (positivo = verso l'alto)
    nco_deg: float = 0.0
    comp: bool = True             # FIR di compensazione della caduta del CIC
    gain_db: float = 0.0          # guadagno digitale nei coefficienti del FIR
    coef: list | None = None      # coefficienti espliciti (sostituiscono comp/gain)
    enable: bool = True

    def fs_in(self, fs: float = FS_AD) -> float:
        """Frequenza dei campioni in ingresso alla DUC."""
        return fs / self.R / (2 if self.hb else 1)


def apply_duc(sdr: LibreSDR, c: DucConfig, select_adif: bool = True) -> dict:
    """Scrive la configurazione, fa APPLY e (se select_adif) mette la sorgente TX dell'ADIF sulla DUC."""
    if not 1 <= c.R <= 8192:
        raise ValueError("R fuori campo (1..8192)")
    rm1, sh, cc = cic_cfg(c.R, c.g)
    gain = 10 ** (c.gain_db / 20)
    coef = c.coef if c.coef is not None else (design_comp(c.R, c.hb, gain=gain) if c.comp else
                                              [int(round(gain * 65536))] + [0] * (NTAPS - 1))
    inc = int(round(c.nco_hz / FS_AD * 2 ** 32)) & 0xFFFFFFFF
    poff = int(round(c.nco_deg / 360 * 2 ** 32)) & 0xFFFFFFFF
    sdr.wr_block(TXD + TX_COEF, [v & 0xFFFFFFFF for v in coef])
    sdr.wr_block(TXD + TX_NCO_INC, [inc, poff, rm1, sh, cc, ((c.const_i & 0xFFFF) << 16) | (c.const_q & 0xFFFF)])
    sdr.wr(TXD + TX_CTRL, int(c.enable) | (int(c.hb) << 1) | (SOURCES[c.src] << 4) | ((c.noise_shift & 15) << 8))
    sdr.wr(TXD + TX_APPLY, 1)
    t = time.perf_counter()
    while sdr.rd(TXD + TX_STATUS) & 2:
        if time.perf_counter() - t > 1.0:
            raise IOError("APPLY della DUC non completato")
        time.sleep(0.002)
    if select_adif:
        ctrl = sdr.rd(ADIF_BASE + ADIF_CTRL) & ~(7 << 4)
        sdr.wr(ADIF_BASE + ADIF_CTRL, ctrl | (ADIF_SRC_DUC << 4))
    return {"coef": coef, "inc": inc, "rm1": rm1, "sh": sh, "c": cc, "fs_in": c.fs_in()}


def duc_status(sdr: LibreSDR) -> dict:
    st = sdr.rd(TXD + TX_STATUS)
    return {"running": bool(st & 1), "busy": bool(st & 2), "ovf_fir": bool(st & 4), "ovf_hb": bool(st & 8),
            "ovf_cic": bool(st & 16), "ovf_mix": bool(st & 32), "underrun_seen": bool(st & 64),
            "underruns": sdr.rd(TXD + TX_UNDERRUNS)}


def tx_off(sdr: LibreSDR) -> None:
    ctrl = sdr.rd(ADIF_BASE + ADIF_CTRL) & ~(7 << 4)
    sdr.wr(ADIF_BASE + ADIF_CTRL, ctrl)
    sdr.wr(TXD + TX_CTRL, 0)
    sdr.wr(TXD + TX_APPLY, 1)
