#!/usr/bin/env python3
"""Genera rtl/lsdr_qsin8192.mem: quarto d'onda del seno, 8192 voci, 17 bit senza segno.
voce i = round(131071 * sin(pi/2 * (i + 0.5) / 8192))   (offset di mezzo passo: simmetria esatta)"""
import math, os
N, A = 8192, 131071
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rtl", "lsdr_qsin8192.mem")
with open(out, "w") as f:
    for i in range(N):
        f.write("%05X\n" % round(A * math.sin(math.pi / 2 * (i + 0.5) / N)))
print("scritto", os.path.normpath(out))
