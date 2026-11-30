#!/usr/bin/env python3
"""Genera rtl/lsdr_dsp_hb_coef.vh: coefficienti del semibanda a 47 tap (Q2.16, unita' = 65536).
Progetto Parks-McClellan (banda 0-0.2 fs_in, arresto da 0.3 fs_in), zeri esatti sui tap pari, centro 0.5.
Richiede scipy (solo per rigenerare; la verifica usa il file .vh)."""
import os
import numpy as np
from scipy import signal
N = 47
c = (N - 1) // 2
h = signal.remez(N, [0, 0.2, 0.3, 0.5], [1, 0], fs=1.0, maxiter=500, grid_density=128)
q = np.round(h * 65536).astype(int)
for i in range(N):
    if (i - c) % 2 == 0 and i != c:
        q[i] = 0
q[c] = 32768
for i in range(c):                       # simmetria esatta
    q[N - 1 - i] = q[i]
# il guadagno in continua resta entro 8/65536 da 1.0 (0.001 dB): ritoccare i tap peggiora l'arresto
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rtl", "lsdr_dsp_hb_coef.vh")
with open(out, "w") as f:
    f.write("// generato da tools/gen_hb_coef.py - semibanda 47 tap, Q2.16. HBC(j) = h[2j], j = 0..%d\n" % (c // 2 + 0))
    f.write("function signed [17:0] hbc(input integer j);\n    case (j)\n")
    for j in range(12):
        f.write("        %d: hbc = %d;\n" % (j, q[2 * j]))
    f.write("        default: hbc = 0;\n    endcase\nendfunction\n")
print("somma tap:", q.sum(), "(65536 = guadagno 1.0)", "h[2j]:", [int(q[2 * j]) for j in range(12)])
