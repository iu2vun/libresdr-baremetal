"""Segnali modulati per il TX da DDR (tx_ddr.py): genera I/Q in banda base alla fs_in della DUC e li riproduce.

    py tx_mod.py am   433.92 [--tone 1000] [--depth 0.8]
    py tx_mod.py nfm  433.92 [--tone 1000] [--dev 3000]
    py tx_mod.py wfm  100.0  [--tone 1000] [--dev 75000]      (R piccolo: usa --R 8 --nohb o simili)
    py tx_mod.py ssb  433.92 [--tone 1000] [--lsb]
    py tx_mod.py ook  433.92 [--baud 1000] [--text TORNADO]   (telecomando ASK/OOK)
    py tx_mod.py fsk  433.92 [--baud 2400] [--dev 2400]       (2-FSK con PRBS o --text)
    py tx_mod.py bpsk|qpsk 433.92 [--baud 10000]              (filtro coseno rialzato, PRBS)
    py tx_mod.py cw   433.92 --khz 100
Opzioni: --R 16 --nohb --amp -6 --atten 40 --wav file.wav (audio per am/nfm/wfm/ssb)
Il segnale viene ripetuto in ciclo dalla DDR (durata --sec, default 1 s, con ripetizione senza salti per i toni).
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

import tx_engine as T
from lsdr_net import LibreSDR
from tx_ddr import TxDdr


def audio(fs: float, sec: float, tone: float, wav: str | None) -> np.ndarray:
    n = int(round(sec * fs / 32)) * 32
    if wav:
        import wave
        w = wave.open(wav, "rb")
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(1)
        fa = w.getframerate()
        t = np.arange(n) / fs
        return np.interp(t * fa % (len(x) / fa), np.arange(len(x)) / fa, x) * 0.9
    f = round(tone * n / fs) * fs / n                  # frequenza esatta: periodo intero nel buffer
    return np.sin(2 * np.pi * f * np.arange(n) / fs)


def bits_from(text: str | None, n: int, seed: int = 7) -> np.ndarray:
    if text:
        b = np.unpackbits(np.frombuffer(text.encode(), np.uint8))
        return np.resize(b, n)
    return np.random.default_rng(seed).integers(0, 2, n)


def rrc(beta: float, sps: int, span: int = 8) -> np.ndarray:
    t = (np.arange(-span * sps, span * sps + 1)) / sps
    with np.errstate(all="ignore"):
        h = (np.sin(np.pi * t * (1 - beta)) + 4 * beta * t * np.cos(np.pi * t * (1 + beta))) / (np.pi * t * (1 - (4 * beta * t) ** 2))
    h[span * sps] = 1 - beta + 4 * beta / np.pi
    s = abs(1 - (4 * beta * t) ** 2) < 1e-9
    h[s] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
    return h / np.sqrt(np.sum(h ** 2))


def make(mode: str, fs: float, a) -> np.ndarray:
    if mode in ("am", "nfm", "wfm", "ssb"):
        x = audio(fs, a.sec, a.tone, a.wav)
        if mode == "am":
            return (1 + a.depth * x) / (1 + a.depth) + 0j
        if mode in ("nfm", "wfm"):
            return np.exp(1j * 2 * np.pi * a.dev * np.cumsum(x) / fs)
        from scipy.signal import hilbert
        z = hilbert(x)
        return (np.conj(z) if a.lsb else z) / 1.0
    if mode == "cw":
        n = int(round(a.sec * fs / 32)) * 32
        f = round(a.khz * 1e3 * n / fs) * fs / n
        return np.exp(2j * np.pi * f * np.arange(n) / fs)
    # digitali: la durata viene arrotondata a un numero intero di simboli e a multipli di 32 campioni
    sps = max(2, int(round(fs / a.baud)))
    nsym = max(64, int(a.sec * a.baud))
    while (nsym * sps) % 32:
        nsym += 1
    if mode == "ook":
        b = bits_from(a.text, nsym).astype(float)
        env = np.convolve(np.repeat(b, sps), np.ones(max(1, sps // 8)) / max(1, sps // 8), "same")
        return env + 0j
    if mode == "fsk":
        b = bits_from(a.text, nsym) * 2.0 - 1
        g = np.repeat(b, sps)
        g = np.convolve(g, np.ones(max(1, sps // 2)) / max(1, sps // 2), "same")
        return np.exp(1j * 2 * np.pi * a.dev * np.cumsum(g) / fs)
    if mode in ("bpsk", "qpsk"):
        if mode == "bpsk":
            s = bits_from(a.text, nsym) * 2.0 - 1 + 0j
        else:
            b = bits_from(a.text, 2 * nsym)
            s = ((b[0::2] * 2 - 1) + 1j * (b[1::2] * 2 - 1)) / np.sqrt(2)
        up = np.zeros(nsym * sps, complex)
        up[::sps] = s
        y = np.convolve(np.concatenate([up[-8 * sps:], up, up[:8 * sps]]), rrc(0.35, sps), "same")[8 * sps:-8 * sps]
        return y
    raise ValueError(mode)


def main() -> int:
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("mode", choices=("am", "nfm", "wfm", "ssb", "ook", "fsk", "bpsk", "qpsk", "cw"))
    ap.add_argument("lo_mhz", type=float)
    ap.add_argument("--tone", type=float, default=1000.0)
    ap.add_argument("--depth", type=float, default=0.8)
    ap.add_argument("--dev", type=float, default=None)
    ap.add_argument("--baud", type=float, default=2400.0)
    ap.add_argument("--khz", type=float, default=100.0)
    ap.add_argument("--text", default=None)
    ap.add_argument("--wav", default=None)
    ap.add_argument("--lsb", action="store_true")
    ap.add_argument("--sec", type=float, default=1.0)
    ap.add_argument("--R", type=int, default=16)
    ap.add_argument("--nohb", action="store_true")
    ap.add_argument("--amp", type=float, default=-6.0)
    ap.add_argument("--atten", type=float, default=40.0)
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--dry", action="store_true", help="solo genera e stampa, senza scheda")
    a = ap.parse_args()
    if a.dev is None:
        a.dev = {"nfm": 3000.0, "wfm": 75000.0, "fsk": 2400.0}.get(a.mode, 0.0)
    duc = T.DucConfig(R=a.R, hb=not a.nohb)
    fs = duc.fs_in()
    iq = make(a.mode, fs, a)
    iq = iq / max(1e-9, np.max(np.abs(iq)))
    print("%s: %d campioni a %.3f kS/s (%.3f s), picco 1.0 -> %.1f dBFS" % (a.mode, len(iq), fs / 1e3, len(iq) / fs, a.amp))
    if a.dry:
        return 0
    sdr = LibreSDR(a.ip)
    t = TxDdr(sdr)
    st = sdr.ad_status()
    if not st["ready"] or not st["fdd"]:
        print("Inizializzazione AD9363...")
        sdr.ad_init(fdd=True)
        sdr.set_rate(T.FS_AD)
        sdr.tune()
    sdr.set_tx_lo(a.lo_mhz * 1e6)
    sdr.set_tx_atten(0, int(a.atten * 1000))
    r = t.play(iq, loop=True, duc=duc, amp_db=a.amp)
    time.sleep(0.3)
    s = t.status()
    print("TX attivo a %.6f MHz (%d campioni in ciclo). DMA attiva %s, errore %s, a secco %d. Ctrl+C o 'py tx_ddr.py off' per spegnere." %
          (a.lo_mhz, r["samples"], s["dma_active"], s["dma_err"], s["starved"]))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        t.stop()
        sdr.set_tx_atten(0, 89750)
        print("TX spento")
    return 0


if __name__ == "__main__":
    sys.exit(main())
