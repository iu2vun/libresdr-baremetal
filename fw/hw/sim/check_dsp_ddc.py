#!/usr/bin/env python3
"""Verifica end-to-end della catena DDC lsdr_dsp_ddc (mixer -> CIC -> FIR -> semibanda):
uscita bit-exact contro la composizione dei modelli interi dei singoli blocchi, piu' una prova
fisica (tono con offset rispetto all'NCO: frequenza e ampiezza in uscita).
Uso (Windows): py check_dsp_ddc.py     (serve Icarus Verilog nel PATH)"""
import os, re, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
NST, NT, NHB, Q = 5, 15, 47, 16
rom = [int(l, 16) for l in open(os.path.join(RTL, "lsdr_qsin8192.mem")).read().split()]

# ---------------- modelli ----------------
def qsin(q, idx):
    a = (~idx & 0x1FFF) if (q & 1) else idx
    v = rom[a]
    return -v if (q >> 1) & 1 else v

def mix_model(xi, xq, inc, poff):
    n = len(xi)
    ph = (np.arange(n, dtype=np.uint64) * np.uint64(inc) + np.uint64(poff)) & np.uint64(0xFFFFFFFF)
    q = (ph >> np.uint64(30)).astype(np.int64)
    idx = ((ph >> np.uint64(17)) & np.uint64(0x1FFF)).astype(np.int64)
    s = np.array([qsin(int(a), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    c = np.array([qsin(int((a + 1) & 3), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    return (xi * c + xq * s + 32) >> 6, (xq * c - xi * s + 32) >> 6

def cic_cfg(R, g=0):
    Gt = R ** NST
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    sh = ceil_l - g
    C = min(((1 << (ceil_l + 17)) + Gt // 2) // Gt, (1 << 18) - 1)
    return R - 1, sh, C

def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v

def cic_model(x, R, sh, C):
    M = 1 << 96
    acc = [0] * NST; prev = [0] * NST; cnt = 0; out = []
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
            w = (sx(d, 96) << 8) >> sh
            w = max(-(1 << 31), min((1 << 31) - 1, w))
            q = (w * C + (1 << 24)) >> 25
            out.append(max(-(1 << 23), min((1 << 23) - 1, q)))
        else:
            cnt += 1
    return np.array(out, dtype=np.int64)

def sat24(v):
    return max(-(1 << 23), min((1 << 23) - 1, v))

def fir_model(x, ci):
    xo = [int(v) for v in x]
    out = []
    for n in range(len(xo)):
        s = sum(int(ci[k]) * xo[n - k] for k in range(len(ci)) if n - k >= 0)
        out.append(sat24((s + (1 << (Q - 1))) >> Q))
    return np.array(out, dtype=np.int64)

def load_hb():
    txt = open(os.path.join(RTL, "lsdr_dsp_hb_coef.vh")).read()
    ev = {int(a): int(b) for a, b in re.findall(r"(\d+):\s*hbc\s*=\s*(-?\d+);", txt)}
    h = np.zeros(NHB, dtype=np.int64)
    for j, v in ev.items():
        h[2 * j] = v; h[NHB - 1 - 2 * j] = v
    h[(NHB - 1) // 2] = 32768
    return h

def hb_model(x, h):
    xo = [int(v) for v in x]
    out = []
    for n in range(1, len(xo), 2):
        s = sum(int(h[k]) * xo[n - k] for k in range(NHB) if n - k >= 0)
        out.append(sat24((s + (1 << (Q - 1))) >> Q))
    return np.array(out, dtype=np.int64)

def design_comp(ntaps, fp, nst=5, fstop_w=0.02):
    hh = (ntaps - 1) // 2
    f = np.linspace(0, 0.5, 2001)
    sinc = np.sinc(f) ** nst
    des = np.where(f <= fp, 1.0 / sinc, 1.0 / np.sinc(fp) ** nst)
    w = np.where(f <= fp, 1.0, fstop_w)
    A = np.column_stack([np.ones_like(f)] + [2 * np.cos(2 * np.pi * f * k) for k in range(1, hh + 1)])
    sol = np.linalg.lstsq(A * w[:, None], des * w, rcond=None)[0]
    return np.round(np.concatenate([sol[:0:-1], sol]) * (1 << Q)).astype(np.int64)

def chain_model(xi, xq, inc, poff, R, g, ci, hb_on, hb):
    mi, mq = mix_model(xi, xq, inc, poff)
    rm1, sh, C = cic_cfg(R, g)
    out = []
    for ch in (mi, mq):
        y = cic_model(ch, R, sh, C)
        y = fir_model(y, ci)
        if hb_on:
            y = hb_model(y, hb)
        out.append(y)
    return out[0], out[1]

# ---------------- simulazione ----------------
def run(xi, xq, inc, poff, R, g, ci, hb_on, mode):
    rm1, sh, C = cic_cfg(R, g)
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%06X\n" % (((int(a) & 0xFFF) << 12) | (int(b) & 0xFFF)))
    with open(os.path.join(RTL, "coef.hex"), "w") as f:
        for c in ci:
            f.write("%05X\n" % (int(c) & 0x3FFFF))
    srcs = ["lsdr_dsp_ddc.v", "lsdr_dsp_mix.v", "lsdr_dsp_nco.v", "lsdr_dsp_cic.v", "lsdr_dsp_fir.v", "lsdr_dsp_hb.v"]
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-I", RTL, "-o", vvp, os.path.join(HW, "sim", "tb_dsp_ddc.v")]
                              + [os.path.join(RTL, s) for s in srcs])
        out = subprocess.check_output(["vvp", vvp, "+inc=%d" % inc, "+poff=%d" % poff, "+rm1=%d" % rm1,
                                       "+sh=%d" % sh, "+c=%d" % C, "+hb=%d" % int(hb_on), "+ncoef=%d" % len(ci),
                                       "+mode=%d" % mode, "+n=%d" % len(xi)], cwd=RTL, text=True)
        shutil.move(os.path.join(RTL, "out.txt"), os.path.join(work, "out.txt"))
        d = np.loadtxt(os.path.join(work, "out.txt"), dtype=np.int64, ndmin=2)
    info = [l for l in out.splitlines() if l.startswith("uscite")][0]
    return d[:, 0], d[:, 1], info

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(3)
    hb = load_hb()
    comp = design_comp(NT, 0.2)
    ok = True
    try:
        def tone(n, f, A):
            t = np.arange(n)
            return (np.round(A * np.cos(2 * np.pi * f * t)).astype(np.int64),
                    np.round(A * np.sin(2 * np.pi * f * t)).astype(np.int64))
        n1 = 6000
        t1 = tone(n1, 0.123, 1800)
        scen = [
            ("R=8, FIR comp., semibanda, spaz. 4", t1, 0x1F9DB22D, 0, 8, 0, comp, True, 0),
            ("R=5, FIR casuale, senza semibanda, spaz. 2",
             (rng.integers(-2048, 2048, n1), rng.integers(-2048, 2048, n1)), 0x0A3D70A4, 12345, 5, 0,
             rng.integers(-40000, 40000, NT), False, 1),
            ("R=1 (CIC passante), semibanda, spaz. 2",
             (rng.integers(-2048, 2048, 3000), rng.integers(-2048, 2048, 3000)), 0x30000000, 0, 1, 0,
             comp, True, 1),
            ("R=37, spaz. casuale, g=2", (rng.integers(-2048, 2048, 20000), rng.integers(-2048, 2048, 20000)),
             0x55555555, 7, 37, 2, comp, True, 2),
        ]
        for name, (xi, xq), inc, poff, R, g, ci, hb_on, mode in scen:
            mi, mq = chain_model(xi, xq, inc, poff, R, g, ci, hb_on, hb)
            ri, rq, info = run(xi, xq, inc, poff, R, g, ci, hb_on, mode)
            good = len(ri) == len(mi) and np.array_equal(ri, mi) and np.array_equal(rq, mq)
            print("%-48s uscite %5d  bit-exact: %s  (%s)" % (name, len(ri), "OK" if good else "ERRORE", info))
            ok &= good

        # prova fisica: tono a f_in = f_nco + df, uscita a frequenza df*R*2 (fs_out = fs/(2R))
        R, N = 16, 65536
        f_nco = 0.31234
        inc = int(round(f_nco * 2**32))
        f_nco = inc / 2**32
        df = 0.0004
        A = 1500
        xi, xq = tone(N, f_nco + df, A)
        ri, rq, _ = run(xi, xq, inc, 0, R, 0, comp, True, 1)
        y = (ri + 1j * rq)[64:]
        fo = df * R * 2                                   # frazione di fs_out
        sp = np.abs(np.fft.fft(y * np.hanning(len(y))))
        kpk = int(np.argmax(sp))
        fpk = (kpk if kpk < len(y) // 2 else kpk - len(y)) / len(y)
        amp = np.mean(np.abs(y))
        f_cic = df * R                                    # frazione di fs_cic_out
        h_cic = (np.sin(np.pi * f_cic) / (R * np.sin(np.pi * df))) ** NST
        h_fir = abs(np.sum(comp / 2.0**Q * np.exp(-2j * np.pi * f_cic * np.arange(NT))))
        h_hb = abs(np.sum(hb / 2.0**Q * np.exp(-2j * np.pi * f_cic * np.arange(NHB))))
        teo = A * 2048 * h_cic * h_fir * h_hb
        print("prova fisica: picco a %.5f fs_out (atteso %.5f); ampiezza %.0f (teorica %.0f, scarto %.3f dB)" %
              (fpk, fo, amp, teo, 20 * np.log10(amp / teo)))
        ok &= abs(fpk - fo) < 2.0 / len(y) and abs(20 * np.log10(amp / teo)) < 0.05
    finally:
        for fn in ("in.hex", "coef.hex"):
            p = os.path.join(RTL, fn)
            if os.path.exists(p):
                os.remove(p)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
