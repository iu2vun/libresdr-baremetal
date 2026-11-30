#!/usr/bin/env python3
"""duc_model.py - modello bit-exact della catena TX in PL (lsdr_tx + lsdr_duc), con interi Python.

sorgente -> FIR 15 prese Q2.16 -> semibanda x2 (escludibile) -> CIC a interpolazione x R -> NCO + mixer -> 12 bit
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
RTL = os.path.normpath(os.path.join(HERE, "..", "rtl"))
NST = 5
Q = 16
_ROM = None
_HB = None


def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def sat(v, bits):
    return max(-(1 << (bits - 1)), min((1 << (bits - 1)) - 1, v))


def rom():
    global _ROM
    if _ROM is None:
        _ROM = [int(t, 16) for t in open(os.path.join(RTL, "lsdr_qsin8192.mem")).read().split()]
    return _ROM


def qsin(q, idx):
    a = (~idx & 0x1FFF) if (q & 1) else idx
    v = rom()[a]
    return -v if (q >> 1) & 1 else v


def hb_taps():
    """g_i = 2 h[2i], i = 0..23 (semibanda a 47 prese della DDC, simmetrico)."""
    global _HB
    if _HB is None:
        txt = open(os.path.join(RTL, "lsdr_dsp_hb_coef.vh")).read()
        ev = {int(a): int(b) for a, b in re.findall(r"(\d+):\s*hbc\s*=\s*(-?\d+);", txt)}
        _HB = [2 * ev[i] if i <= 11 else 2 * ev[23 - i] for i in range(24)]
    return _HB


def cic_cfg(R, g=0):
    """(R-1, sh, C) per il CIC a interpolazione: guadagno R^4."""
    Gt = R ** (NST - 1)
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    sh = ceil_l - g
    C = min(((1 << (ceil_l + 17)) + Gt // 2) // Gt, (1 << 18) - 1)
    return R - 1, sh, C


def source(kind, n, const=0, nsh=4):
    """Campioni (I, Q) a 24 bit della sorgente: 'const' (CONST [31:16] I, [15:0] Q) o 'noise' (xorshift32)."""
    out = []
    if kind == "const":
        i, q = sx(const >> 16, 16) << 8, sx(const, 16) << 8
        return [(i, q)] * n
    x = 0x1234ABCD
    for _ in range(n):
        out.append(((sx(x >> 16, 16) << 8) >> nsh, (sx(x, 16) << 8) >> nsh))
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
    return out


def fir(x, c):
    out, ovf = [], False
    for n in range(len(x)):
        s = sum(c[k] * x[n - k] for k in range(len(c)) if n - k >= 0)
        y = (s + (1 << (Q - 1))) >> Q
        ovf |= y != sat(y, 24)
        out.append(sat(y, 24))
    return out, ovf


def hb_interp(x):
    g = hb_taps()
    out, ovf = [], False
    for n in range(len(x)):
        s = sum(g[i] * x[n - i] for i in range(24) if n - i >= 0)
        y = (s + (1 << 15)) >> 16
        ovf |= y != sat(y, 24)
        out.append(sat(y, 24))
        out.append(x[n - 11] if n >= 11 else 0)
    return out, ovf


def cic_interp(x, R, sh, C, nout):
    M = 1 << 96
    prev = [0] * NST
    acc = [0] * NST
    out, ovf = [], False
    k = 0
    while len(out) < nout:
        if k >= len(x):
            break
        d = x[k] % M
        k += 1
        for s in range(NST):                      # pettini alla frequenza d'ingresso
            nd = (d - prev[s]) % M
            prev[s] = d
            d = nd
        for r in range(R):                        # R uscite: ingresso d poi R-1 zeri
            u = d if r == 0 else 0
            for s in range(NST):
                acc[s] = (acc[s] + u) % M
                u = acc[s]
            w = (sx(u, 96) << 8) >> sh
            if w != sat(w, 32):
                ovf = True
            w = sat(w, 32)
            y = (w * C + (1 << 24)) >> 25
            ovf |= y != sat(y, 24)
            out.append(sat(y, 24))
            if len(out) >= nout:
                break
    return out, ovf


def mixer(xi, xq, inc, poff):
    oi, oq, ovf = [], [], False
    for n, (a, b) in enumerate(zip(xi, xq)):
        ph = (n * inc + poff) & 0xFFFFFFFF
        q, idx = ph >> 30, (ph >> 17) & 0x1FFF
        s, c = qsin(q, idx), qsin((q + 1) & 3, idx)
        yi = (a * c - b * s + (1 << 28)) >> 29
        yq = (a * s + b * c + (1 << 28)) >> 29
        ovf |= yi != sat(yi, 12) or yq != sat(yq, 12)
        oi.append(sat(yi, 12))
        oq.append(sat(yq, 12))
    return oi, oq, ovf


def duc(n_out, coef, R, hb_on=True, inc=0, poff=0, src="noise", const=0, nsh=4, g=0):
    """n_out campioni d'uscita (I, Q a 12 bit) e i flag di saturazione {fir, hb, cic, mix}."""
    rm1, sh, C = cic_cfg(R, g)
    n_in = n_out // (R * (2 if hb_on else 1)) + 40
    xs = source(src, n_in, const, nsh)
    res, flags = [], {}
    for ch in (0, 1):
        x = [v[ch] for v in xs]
        y, flags["fir%d" % ch] = fir(x, coef)
        if hb_on:
            y, flags["hb%d" % ch] = hb_interp(y)
        y, flags["cic%d" % ch] = cic_interp(y, R, sh, C, n_out)
        res.append(y)
    oi, oq, mo = mixer(res[0], res[1], inc, poff)
    f = {"fir": flags["fir0"] or flags["fir1"], "hb": flags.get("hb0", False) or flags.get("hb1", False),
         "cic": flags["cic0"] or flags["cic1"], "mix": mo}
    return oi, oq, f
