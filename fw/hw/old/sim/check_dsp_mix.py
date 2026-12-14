#!/usr/bin/env python3
"""Verifica del mixer lsdr_dsp_mix: confronto bit-exact con un modello intero e
misura della spuria rispetto al mixer ideale. Uso (Windows): py check_dsp_mix.py"""
import os, shutil, subprocess, sys, tempfile, math
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
N = 65536
rom = [int(l, 16) for l in open(os.path.join(RTL, "lsdr_qsin8192.mem")).read().split()]
assert len(rom) == 8192

def qsin(q, idx):
    a = (~idx & 0x1FFF) if (q & 1) else idx
    v = rom[a]
    return -v if (q >> 1) & 1 else v

def model(xi, xq, inc, poff):
    n = len(xi)
    ph = (np.arange(n, dtype=np.uint64) * np.uint64(inc) + np.uint64(poff)) & np.uint64(0xFFFFFFFF)
    q = (ph >> np.uint64(30)).astype(np.int64)
    idx = ((ph >> np.uint64(17)) & np.uint64(0x1FFF)).astype(np.int64)
    s = np.array([qsin(int(a), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    c = np.array([qsin(int((a + 1) & 3), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    si = xi * c + xq * s
    sq = xq * c - xi * s
    return (si + 32) >> 6, (sq + 32) >> 6, ph

def run(name, xi, xq, inc, poff, mode, work):
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%06X\n" % (((int(a) & 0xFFF) << 12) | (int(b) & 0xFFF)))
    vvp = os.path.join(work, "t.vvp")
    subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(HW, "sim", "tb_dsp_mix.v"),
                           os.path.join(RTL, "lsdr_dsp_mix.v"), os.path.join(RTL, "lsdr_dsp_nco.v")])
    out = subprocess.check_output(["vvp", vvp, "+inc=%d" % inc, "+poff=%d" % poff, "+mode=%d" % mode,
                                   "+n=%d" % len(xi)], cwd=RTL, text=True)
    # il tb apre i file nella cartella corrente: sposta
    shutil.move(os.path.join(RTL, "out.txt"), os.path.join(work, "out.txt"))
    print(name, "|", [l for l in out.splitlines() if "latenza" in l][0])
    d = np.loadtxt(os.path.join(work, "out.txt"), dtype=np.int64)
    return d[:, 0], d[:, 1]

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH: installa Icarus Verilog (Windows: bleez.com/iverilog) "
                 "e riapri il terminale")
    ok = True
    rng = np.random.default_rng(1)
    with tempfile.TemporaryDirectory() as work:
        # file in.hex deve stare in RTL (cwd del tb)
        try:
            n = np.arange(N)
            k_in, k_nco = 8533, 8000
            amp = 2000
            xi = np.round(amp * np.cos(2 * np.pi * k_in * n / N)).astype(np.int64)
            xq = np.round(amp * np.sin(2 * np.pi * k_in * n / N)).astype(np.int64)
            scen = [
                ("coerente, valid ogni 4 clk", xi, xq, k_nco * 65536, 0, 0),
                ("coerente, valid a ogni clk", xi, xq, k_nco * 65536, 0, 1),
                ("NCO arbitrario + poff, gap casuali",
                 rng.integers(-2048, 2048, N), rng.integers(-2048, 2048, N), 0x12345678, 0x0F00BA11, 2),
                ("fondo scala -2048, valid ogni 4 clk",
                 np.full(N, -2048), np.full(N, -2048), 0x2AAAAAAB, 0, 0),
            ]
            for name, a, b, inc, poff, mode in scen:
                yi, yq, ph = model(a, b, inc, poff)
                ri, rq = run(name, a, b, inc, poff, mode, work)
                good = len(ri) == N and np.array_equal(ri, yi) and np.array_equal(rq, yq)
                print("   bit-exact:", "OK" if good else "ERRORE",
                      "| max|y| = %d (limite 8388607)" % max(abs(ri).max(), abs(rq).max()))
                ok &= good
                if name.startswith("coerente") and mode == 0:
                    # spuria rispetto al mixer ideale
                    th = 2 * np.pi * ph.astype(np.float64) / 2.0**32
                    ideal = (a * np.cos(th) + b * np.sin(th) + 1j * (b * np.cos(th) - a * np.sin(th))) * 131071 / 64
                    y = ri + 1j * rq
                    S = np.abs(np.fft.fft(y)) / N
                    pk = S.max()
                    E = np.abs(np.fft.fft(y - ideal)) / N
                    print("   segnale: bin %d, ampiezza %.0f; errore max/segnale = %.1f dBc"
                          % (S.argmax(), pk, 20 * np.log10(E.max() / pk)))
                    print("   (errore del mixer rispetto all'ideale; include troncamento di fase a 15 bit)")
        finally:
            if os.path.exists(os.path.join(RTL, "in.hex")):
                os.remove(os.path.join(RTL, "in.hex"))
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
