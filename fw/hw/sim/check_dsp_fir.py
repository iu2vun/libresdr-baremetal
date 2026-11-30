#!/usr/bin/env python3
"""Verifica del FIR di compensazione lsdr_dsp_fir: bit-exact contro modello intero e
progetto dei coefficienti di compensazione del CIC (5 stadi).
Uso (Windows): py check_dsp_fir.py     (serve Icarus Verilog nel PATH)"""
import os, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
NT = 15
Q = 16   # bit frazionari dei coefficienti (unita' = 65536)

def design_comp(ntaps, fp, nst=5, fstop_w=0.02):
    """Coefficienti (interi Q2.16, simmetrici) che compensano |sinc|^nst fino a fp (frazione di fs_out).
    Minimi quadrati sulla griglia di frequenza; fuori banda: gain target = valore al bordo, peso basso."""
    assert ntaps % 2 == 1
    h = (ntaps - 1) // 2
    f = np.linspace(0, 0.5, 2001)
    sinc = np.sinc(f) ** nst
    des = np.where(f <= fp, 1.0 / sinc, 1.0 / np.sinc(fp) ** nst)
    w = np.where(f <= fp, 1.0, fstop_w)
    A = np.column_stack([np.ones_like(f)] + [2 * np.cos(2 * np.pi * f * k) for k in range(1, h + 1)])
    sol = np.linalg.lstsq(A * w[:, None], des * w, rcond=None)[0]
    c = np.concatenate([sol[:0:-1], sol])           # c[-h..h]
    ci = np.round(c * (1 << Q)).astype(np.int64)
    assert np.all(np.abs(ci) < (1 << 17)), "coefficiente fuori campo Q2.16"
    return ci

def freq_resp(ci, f):
    k = np.arange(len(ci))
    return np.array([np.sum(ci / 2.0 ** Q * np.exp(-2j * np.pi * ff * k)) for ff in f])

def model(x, ci):
    y = np.zeros(len(x), dtype=object)
    xo = [int(v) for v in x]
    out, sat = [], False
    for n in range(len(xo)):
        s = 0
        for k in range(len(ci)):
            if n - k >= 0:
                s += int(ci[k]) * xo[n - k]
        q = (s + (1 << (Q - 1))) >> Q
        if q > (1 << 23) - 1 or q < -(1 << 23):
            sat = True
        out.append(max(-(1 << 23), min((1 << 23) - 1, q)))
    return np.array(out, dtype=np.int64), sat

def run(xi, xq, ci, mode):
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%012X\n" % (((int(a) & 0xFFFFFF) << 24) | (int(b) & 0xFFFFFF)))
    with open(os.path.join(RTL, "coef.hex"), "w") as f:
        for c in ci:
            f.write("%05X\n" % (int(c) & 0x3FFFF))
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-Ptb_dsp_fir.NT=%d" % NT, "-o", vvp,
                               os.path.join(HW, "sim", "tb_dsp_fir.v"), os.path.join(RTL, "lsdr_dsp_fir.v")])
        out = subprocess.check_output(["vvp", vvp, "+mode=%d" % mode, "+n=%d" % len(xi),
                                       "+ncoef=%d" % len(ci)], cwd=RTL, text=True)
        shutil.move(os.path.join(RTL, "out.txt"), os.path.join(work, "out.txt"))
        d = np.loadtxt(os.path.join(work, "out.txt"), dtype=np.int64, ndmin=2)
    info = [l for l in out.splitlines() if l.startswith("uscite")][0]
    return d[:, 0], d[:, 1], info

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(11)
    ok = True
    try:
        FS = (1 << 23) - 1
        comp = design_comp(NT, 0.2)
        # risposta di compensazione: CIC (sinc^5) * FIR deve essere piatta in banda
        f = np.linspace(0, 0.2, 201)
        tot = 20 * np.log10(np.abs(freq_resp(comp, f)) * np.sinc(f) ** 5)
        rip = tot.max() - tot.min()
        print("compensazione: coefficienti Q2.16 %s" % [int(v) for v in comp])
        print("  planarita' CIC+FIR in 0..0.2 fs_out: %.3f dB (max scarto da 0 dB: %.3f dB)" %
              (rip, np.abs(tot).max()))
        ok &= rip < 0.2
        scen = [
            ("coefficienti di compensazione, spaz. 4", comp, 0, 4000, 1 << 22),
            ("coefficienti casuali, spaz. minima", rng.integers(-60000, 60000, NT), 1, 4000, 1 << 18),
            ("coefficienti casuali, spaz. casuale", rng.integers(-90000, 90000, NT), 2, 5000, 1 << 20),
            ("saturazione (guadagno forte)", np.full(NT, 130000), 1, 2000, FS),
            ("passante di default (nessun caricamento)", np.array([], dtype=np.int64), 0, 1500, FS),
            ("caricamento parziale (3 tap)", np.array([30000, -20000, 10000]), 2, 3000, FS // 3),
        ]
        for name, ci, mode, n, a in scen:
            xi = rng.integers(-a - 1, a + 1, n)
            xq = rng.integers(-a - 1, a + 1, n)
            if len(ci) == 0:
                eff = np.zeros(NT, dtype=np.int64); eff[0] = 1 << Q
            else:
                eff = np.zeros(NT, dtype=np.int64); eff[:len(ci)] = ci
                # tap non scritti restano al default: c[0] solo se non caricato
                if len(ci) < NT:
                    eff[len(ci):] = 0
            mi, si = model(xi, eff)
            mq, sq = model(xq, eff)
            ri, rq, info = run(xi, xq, ci, mode)
            good = len(ri) == n and np.array_equal(ri, mi) and np.array_equal(rq, mq)
            good &= info.endswith("ovf=1") == (si or sq)
            print("%-45s uscite %5d  bit-exact: %s  saturazione: %s" %
                  (name, len(ri), "OK" if good else "ERRORE", "si" if info.endswith("ovf=1") else "no"))
            ok &= good
        # tono in banda attraverso la compensazione: guadagno misurato = |H_fir(f)|
        N = 8192
        ff = 0.15
        A = 3_000_000
        t = np.arange(N)
        xi = np.round(A * np.cos(2 * np.pi * ff * t)).astype(np.int64)
        xq = np.round(A * np.sin(2 * np.pi * ff * t)).astype(np.int64)
        ri, rq, _ = run(xi, xq, comp, 1)
        y = (ri + 1j * rq)[NT:]
        g_meas = 20 * np.log10(np.mean(np.abs(y)) / A)
        g_teo = 20 * np.log10(abs(freq_resp(comp, [ff])[0]))
        print("tono f=%.2f fs: guadagno misurato %.4f dB, teorico %.4f dB" % (ff, g_meas, g_teo))
        ok &= abs(g_meas - g_teo) < 0.01
    finally:
        for fn in ("in.hex", "coef.hex"):
            p = os.path.join(RTL, fn)
            if os.path.exists(p):
                os.remove(p)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
