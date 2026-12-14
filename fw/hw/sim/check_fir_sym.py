#!/usr/bin/env python3
"""Verifica di lsdr_dsp_fir_sym (FIR simmetrico a 127 prese, MAC multiplexati) contro il modello intero,
bit a bit: coefficienti casuali e di progetto, ritmo massimo (un campione ogni 2 cicli) e irregolare,
valori del reset (presa centrale), saturazione con flag persistente.
Uso (Windows): py check_fir_sym.py     (serve Icarus Verilog nel PATH)"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
SIM = os.path.join(HW, "sim")
NU = 64
NT = 2 * NU - 1


def full_taps(hu):
    """NU coefficienti distinti -> NT prese (h[k] = h[NT-1-k])."""
    hu = np.asarray(hu, dtype=np.int64)
    return np.concatenate([hu, hu[-2::-1]])


def fir_model(x, hu):
    """y = sat24((sum h[k] x[n-k] + 2^15) >> 16), linea inizialmente a zero."""
    h = full_taps(hu)
    acc = np.convolve(np.asarray(x, dtype=np.int64), h)[:len(x)]
    y = (acc + (1 << 15)) >> 16
    sat = (y > (1 << 23) - 1) | (y < -(1 << 23))
    return np.clip(y, -(1 << 23), (1 << 23) - 1), bool(sat.any())


def lowpass(fc, ntaps=NT):
    """Passa-basso a finestra di Kaiser (beta 8), fc in cicli per campione; NU coefficienti Q2.16."""
    m = np.arange(ntaps) - (ntaps - 1) / 2
    h = 2 * fc * np.sinc(2 * fc * m) * np.kaiser(ntaps, 8.0)
    h /= h.sum()
    return np.round(h[:NU] * 65536).astype(np.int64)


def run(vvp, name, xi, xq, hu, gap=1, rgap=0, load=True, expect_ovf=None):
    with tempfile.TemporaryDirectory() as work:
        with open(os.path.join(work, "fin.hex"), "w") as f:
            for a, b in zip(xi, xq):
                f.write("%012X\n" % (((int(a) & 0xFFFFFF) << 24) | (int(b) & 0xFFFFFF)))
        with open(os.path.join(work, "fcoef.hex"), "w") as f:
            for c in hu:
                f.write("%05X\n" % (int(c) & 0x3FFFF))
        out = subprocess.check_output(["vvp", vvp, "+n=%d" % len(xi), "+gap=%d" % gap, "+rgap=%d" % rgap,
                                       "+load=%d" % int(load)], cwd=work, text=True)
        d = np.loadtxt(os.path.join(work, "fout.txt"), dtype=np.int64, ndmin=2)
    kv = dict(re.findall(r"(\w+)=(\S+)", out))
    hm = hu if load else np.r_[np.zeros(NU - 1, dtype=np.int64), 65536]
    ei, si = fir_model(xi, hm)
    eq, sq = fir_model(xq, hm)
    good = len(d) == len(xi) and np.array_equal(d[:, 0], ei) and np.array_equal(d[:, 1], eq)
    ovf = int(kv["ovf"])
    ovf_ok = ovf == int(si or sq) and (expect_ovf is None or ovf == int(expect_ovf))
    err = ""
    if not good:
        if len(d) != len(xi):
            err = " (uscite %d su %d)" % (len(d), len(xi))
        else:
            k = int(np.flatnonzero((d[:, 0] != ei) | (d[:, 1] != eq))[0])
            err = " (primo errore al campione %d: %s invece di %s)" % (k, tuple(d[k]), (ei[k], eq[k]))
    print("%-52s campioni %5d  bit-exact: %s  saturazione %d: %s%s" %
          (name, len(d), "OK" if good else "ERRORE", ovf, "OK" if ovf_ok else "ERRORE", err))
    return good and ovf_ok


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(5)
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "f.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(SIM, "tb_fir_sym.v"),
                               os.path.join(RTL, "lsdr_dsp_fir_sym.v")])
        n = 3000
        a = 2.0 ** rng.uniform(0, 23, n)
        xi = np.clip(np.round(a * rng.standard_normal(n)), -2**23, 2**23 - 1).astype(np.int64)
        xq = np.clip(np.round(a * rng.standard_normal(n)), -2**23, 2**23 - 1).astype(np.int64)
        t = np.arange(n)
        ti = np.round(6e6 * np.cos(2 * np.pi * 0.07 * t)).astype(np.int64)
        tq = np.round(6e6 * np.sin(2 * np.pi * 0.31 * t)).astype(np.int64)
        lp = lowpass(0.1)
        small = rng.integers(-3000, 3000, NU)
        ok &= run(vvp, "passa-basso Kaiser fc 0,1, ritmo massimo", ti, tq, lp, gap=1, expect_ovf=False)
        ok &= run(vvp, "coefficienti casuali piccoli, ritmo irregolare", xi, xq, small, gap=1, rgap=1)
        ok &= run(vvp, "coefficienti casuali pieni (saturazione)", xi, xq, rng.integers(-131072, 131072, NU),
                  gap=1, expect_ovf=True)
        ok &= run(vvp, "valori del reset: solo presa centrale (ritardo 63)", xi[:600], xq[:600], lp, gap=2,
                  load=False, expect_ovf=False)
        ext = np.zeros(NU, dtype=np.int64)
        ext[0] = 65536
        ext[NU - 1] = -32768
        ok &= run(vvp, "prese estreme (0, 126) e centrale", ti[:800] // 2, tq[:800] // 2, ext, gap=1,
                  expect_ovf=False)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
