#!/usr/bin/env python3
"""Verifica del decimatore CIC lsdr_dsp_cic: confronto bit-exact con un modello intero
(a precisione piena) e controllo di guadagno e risposta in frequenza.
Uso (Windows): py check_dsp_cic.py     (serve Icarus Verilog nel PATH)"""
import os, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
NST = 5

def cic_cfg(R, g=0):
    """(rm1, sh, C) per il fattore R e il guadagno digitale 2**g."""
    Gt = R ** NST
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    sh = ceil_l - g
    C = ((1 << (ceil_l + 17)) + Gt // 2) // Gt
    C = min(C, (1 << 18) - 1)
    assert 0 <= sh <= 127, "g fuori campo"
    return R - 1, sh, C

def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v

def model_channel(x, R, sh, C):
    M = 1 << 96
    acc = [0] * NST
    cnt = 0
    prev = [0] * NST
    out, sat = [], False
    for xv in x:
        s = int(xv)
        for k in range(NST):
            acc[k] = (acc[k] + s) % M
            s = acc[k]
        if cnt == R - 1:
            cnt = 0
            d = acc[NST - 1]
            for k in range(NST):
                nd = (d - prev[k]) % M
                prev[k] = d
                d = nd
            v = sx(d, 96)
            w = (v << 8) >> sh
            lo, hi = -(1 << 31), (1 << 31) - 1
            if w < lo or w > hi:
                sat = True
            w = max(lo, min(hi, w))
            q = (w * C + (1 << 24)) >> 25
            if q > (1 << 23) - 1 or q < -(1 << 23):
                sat = True
            out.append(max(-(1 << 23), min((1 << 23) - 1, q)))
        else:
            cnt += 1
    return np.array(out, dtype=np.int64), sat

def run(xi, xq, rm1, sh, C, mode):
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%012X\n" % (((int(a) & 0xFFFFFF) << 24) | (int(b) & 0xFFFFFF)))
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(HW, "sim", "tb_dsp_cic.v"),
                               os.path.join(RTL, "lsdr_dsp_cic.v")])
        out = subprocess.check_output(["vvp", vvp, "+rm1=%d" % rm1, "+sh=%d" % sh, "+c=%d" % C,
                                       "+mode=%d" % mode, "+n=%d" % len(xi)], cwd=RTL, text=True)
        shutil.move(os.path.join(RTL, "out.txt"), os.path.join(work, "out.txt"))
        d = np.loadtxt(os.path.join(work, "out.txt"), dtype=np.int64, ndmin=2)
    info = [l for l in out.splitlines() if l.startswith("uscite")][0]
    return d[:, 0], d[:, 1], info

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(7)
    ok = True
    try:
        # (nome, R, g, modo, n campioni, generatore ingresso)
        FS = (1 << 23) - 1
        def rnd(n, a=FS):
            return rng.integers(-a - 1, a + 1, n), rng.integers(-a - 1, a + 1, n)
        scen = [
            ("R=8, spaziatura 4", 8, 0, 0, 6000, rnd),
            ("R=37, spaziatura minima 2", 37, 0, 1, 8000, rnd),
            ("R=100, spaziatura casuale 2..7", 100, 3, 2, 9000, rnd),
            ("R=1 (passante)", 1, 0, 1, 2000, rnd),
            ("R=2, guadagno +5 bit (saturazione)", 2, 5, 0, 3000, lambda n: rnd(n, 700000)),
            ("R=8192, guadagno +40 bit", 8192, 40, 1, 60000, lambda n: rnd(n, 1 << 12)),
            ("R=3, ingresso costante -2^23", 3, 0, 1, 2000,
             lambda n: (np.full(n, -(1 << 23)), np.full(n, -(1 << 23)))),
        ]
        for name, R, g, mode, n, gen in scen:
            xi, xq = gen(n)
            rm1, sh, C = cic_cfg(R, g)
            mi, si = model_channel(xi, R, sh, C)
            mq, sq = model_channel(xq, R, sh, C)
            ri, rq, info = run(xi, xq, rm1, sh, C, mode)
            good = len(ri) == len(mi) and np.array_equal(ri, mi) and np.array_equal(rq, mq)
            ovf_hw = info.endswith("ovf=1")
            good &= (ovf_hw == (si or sq))
            print("%-40s uscite %5d  bit-exact: %s  saturazione: %s" %
                  (name, len(ri), "OK" if good else "ERRORE", "si" if ovf_hw else "no"))
            ok &= good

        # guadagno unitario: ingresso continuo
        for R in (5, 37, 1000):
            n = NST * R * 3 + 50
            dc = 1234567
            rm1, sh, C = cic_cfg(R, 0)
            ri, rq, _ = run(np.full(n, dc), np.full(n, -dc), rm1, sh, C, 1)
            err = ri[-1] - dc
            print("DC R=%-5d ingresso %d -> uscita %d (errore %d LSB, %.4f ppm)" % (R, dc, ri[-1], err, err / dc * 1e6))
            ok &= abs(err) <= 2 + dc * 5e-6

        # risposta di un tono: confronto con la formula teorica di un CIC
        R, N = 16, 4096 * 16
        f = 0.9 / R / 2                      # a meta' tra il centro e il primo zero, in banda
        n = np.arange(N)
        A = 4_000_000
        xi = np.round(A * np.cos(2 * np.pi * f * n)).astype(np.int64)
        xq = np.round(A * np.sin(2 * np.pi * f * n)).astype(np.int64)
        rm1, sh, C = cic_cfg(R, 0)
        ri, rq, _ = run(xi, xq, rm1, sh, C, 1)
        y = (ri + 1j * rq)[2 * NST:]
        amp = np.mean(np.abs(y))
        h = (np.sin(np.pi * f * R) / (R * np.sin(np.pi * f))) ** NST
        print("tono f=%.5f fs: guadagno misurato %.4f dB, teorico %.4f dB" %
              (f, 20 * np.log10(amp / A), 20 * np.log10(abs(h))))
        ok &= abs(20 * np.log10(amp / A) - 20 * np.log10(abs(h))) < 0.01
    finally:
        if os.path.exists(os.path.join(RTL, "in.hex")):
            os.remove(os.path.join(RTL, "in.hex"))
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
