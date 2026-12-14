#!/usr/bin/env python3
"""Genera le ROM dei fattori di rotazione dell'FFT (rtl/lsdr_fft_twT.mem): per ogni tabella T,
T/4 voci {wr[24:0], wi[24:0]} in esadecimale (50 bit), wr = round(2^23 cos), wi = -round(2^23 sin).
Stesse formule di fft_model.twiddle_table."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fft_model as M

RTL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rtl")
for T in (8192, 4096, 1024, 256, 64, 16):
    with open(os.path.join(RTL, "lsdr_fft_tw%d.mem" % T), "w") as f:
        for wr, wi in M.twiddle_table(T):
            f.write("%013X\n" % (((wr & 0x1FFFFFF) << 25) | (wi & 0x1FFFFFF)))
    print("lsdr_fft_tw%d.mem: %d voci" % (T, T // 4))
