#!/usr/bin/env python3
"""Verifica del semibanda lsdr_dsp_hb: bit-exact contro modello intero (coefficienti letti da
rtl/lsdr_dsp_hb_coef.vh) e controllo della risposta in frequenza.
Uso (Windows): py check_dsp_hb.py     (serve Icarus Verilog nel PATH)"""
import os, re, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
N = 47

def load_coefs():
    txt = open(os.path.join(RTL, "lsdr_dsp_hb_coef.vh")).read()
    ev = {int(a): int(b) for a, b in re.findall(r"(\d+):\s*hbc\s*=\s*(-?\d+);", txt)}
    h = np.zeros(N, dtype=np.int64)
    c = (N - 1) // 2
    for j, v in ev.items():
        h[2 * j] = v
        h[N - 1 - 2 * j] = v
    h[c] = 32768
    return h

def model(x, h):
    xo = [int(v) for v in x]
    out, sat = [], False
    for n in range(1, len(xo), 2):
        s = 0
        for k in range(N):
            if n - k >= 0:
                s += int(h[k]) * xo[n - k]
        q = (s + 32768) >> 16
        if q > (1 << 23) - 1 or q < -(1 << 23):
            sat = True
        out.append(max(-(1 << 23), min((1 << 23) - 1, q)))
    return np.array(out, dtype=np.int64), sat

def run(xi, xq, mode):
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%012X\n" % (((int(a) & 0xFFFFFF) << 24) | (int(b) & 0xFFFFFF)))
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-I", RTL, "-o", vvp, os.path.join(HW, "sim", "tb_dsp_hb.v"),
                               os.path.join(RTL, "lsdr_dsp_hb.v")])
        out = subprocess.check_output(["vvp", vvp, "+mode=%d" % mode, "+n=%d" % len(xi)], cwd=RTL, text=True)
        shutil.move(os.path.join(RTL, "out.txt"), os.path.join(work, "out.txt"))
        d = np.loadtxt(os.path.join(work, "out.txt"), dtype=np.int64, ndmin=2)
    info = [l for l in out.splitlines() if l.startswith("uscite")][0]
    return d[:, 0], d[:, 1], info

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(5)
    h = load_coefs()
    ok = True
    # proprieta' dei coefficienti
    print("somma coefficienti: %d (65536 = guadagno 1.0, tolleranza 16); simmetria: %s" %
          (h.sum(), "OK" if np.array_equal(h, h[::-1]) else "ERRORE"))
    ok &= abs(h.sum() - 65536) <= 16 and np.array_equal(h, h[::-1])
    w = np.linspace(0, 0.5, 8001)
    H = np.array([np.sum(h / 65536.0 * np.exp(-2j * np.pi * f * np.arange(N))) for f in w])
    a = 20 * np.log10(np.abs(H) + 1e-15)
    stop = a[w >= 0.3].max()
    rip = a[w <= 0.2].max() - a[w <= 0.2].min()
    print("risposta: arresto (>=0.3 fs_in) %.1f dB, ondulazione banda (<=0.2) %.4f dB" % (stop, rip))
    ok &= stop < -75 and rip < 0.01
    try:
        FS = (1 << 23) - 1
        scen = [
            ("casuale, spaziatura 4", 0, 4000, FS // 2),
            ("casuale, spaziatura minima 2", 1, 4000, FS // 2),
            ("casuale, spaziatura 2..7", 2, 5000, FS // 2),
            ("saturazione (segni casuali a fondo scala)", 1, 2000, FS),
        ]
        for name, mode, n, a_ in scen:
            if name.startswith("saturazione"):
                xi = rng.choice([-FS, FS], n).astype(np.int64)   # segni casuali a fondo scala: la somma supera il campo
                xq = rng.choice([-FS, FS], n).astype(np.int64)
            else:
                xi = rng.integers(-a_ - 1, a_ + 1, n)
                xq = rng.integers(-a_ - 1, a_ + 1, n)
            mi, si = model(xi, h)
            mq, sq = model(xq, h)
            ri, rq, info = run(xi, xq, mode)
            good = len(ri) == len(mi) and np.array_equal(ri, mi) and np.array_equal(rq, mq)
            good &= info.endswith("ovf=1") == (si or sq)
            print("%-40s uscite %5d  bit-exact: %s  saturazione: %s" %
                  (name, len(ri), "OK" if good else "ERRORE", "si" if info.endswith("ovf=1") else "no"))
            ok &= good
        # toni: banda utile e banda con alias
        n = 8192
        t = np.arange(n)
        A = 4_000_000
        for f0, label in ((0.1, "in banda"), (0.35, "in arresto")):
            xi = np.round(A * np.cos(2 * np.pi * f0 * t)).astype(np.int64)
            xq = np.round(A * np.sin(2 * np.pi * f0 * t)).astype(np.int64)
            ri, rq, _ = run(xi, xq, 1)
            y = (ri + 1j * rq)[N // 2:]
            g = 20 * np.log10(np.mean(np.abs(y)) / A)
            gt = 20 * np.log10(abs(np.sum(h / 65536.0 * np.exp(-2j * np.pi * f0 * np.arange(N)))))
            print("tono %.2f fs_in (%s): guadagno misurato %.3f dB, teorico %.3f dB" % (f0, label, g, gt))
            ok &= abs(g - gt) < (0.01 if f0 < 0.2 else 0.5)
    finally:
        p = os.path.join(RTL, "in.hex")
        if os.path.exists(p):
            os.remove(p)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
