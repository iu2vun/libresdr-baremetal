#!/usr/bin/env python3
"""fft_model.py - modello di riferimento dell'FFT in PL (lsdr_fft): pipeline SDF radix-2^2 DIF.

Stadi per N massimo 8192 (in ordine), ciascuno con il suo ritardo d:
  p0: BF2II (d 4096)          + MUL0 (tabella T 8192)   - solo con N = 8192, in modo radix-2
  p1: BF2I (2048) BF2II (1024) + MUL1 (T 4096)
  p2: BF2I (512)  BF2II (256)  + MUL2 (T 1024)
  p3: BF2I (128)  BF2II (64)   + MUL3 (T 256)
  p4: BF2I (32)   BF2II (16)   + MUL4 (T 64)
  p5: BF2I (8)    BF2II (4)    + MUL5 (T 16)
  p6: BF2I (2)    BF2II (1)
Per N = 2^L si attivano gli stadi con ritardo <= N/2; se L e' dispari il primo stadio attivo e' un BF2II
in modo radix-2 (niente -j, rotazione W_N^n sulle differenze).
Il modello lavora su un vettore indicizzato dalla posizione nel flusso: e' esattamente l'ordine dei
campioni nella pipeline. Uscita in ordine bit-reverse: X[bitrev(j)] alla posizione j.
Aritmetica intera: somme esatte, rotazioni con twiddle a 25 bit (1.0 = 2^23) e arrotondamento
(p + 2^22) >> 23 su ciascuna componente. Finestra: (x * w + 2^16) >> 17, w in 0..131071 (17 bit).
"""
import math

NMAX_L = 13
TW_FRAC = 23
WIN_FRAC = 17

PAIRS = [  # (p, D, T)
    (0, 4096, 8192), (1, 1024, 4096), (2, 256, 1024), (3, 64, 256), (4, 16, 64), (5, 4, 16), (6, 1, None)]


def twiddle_table(T):
    """voci r = 0..T/4-1: (wr, wi) = round(2^23 cos(2 pi r/T)), -round(2^23 sin(2 pi r/T))"""
    s = 1 << TW_FRAC
    return [(int(round(s * math.cos(2 * math.pi * r / T))), -int(round(s * math.sin(2 * math.pi * r / T))))
            for r in range(T // 4)]


_TABLES = {}


def twiddle(T, e):
    """W_T^e in interi: (-j)^q * tabella[r], e = q*T/4 + r"""
    if T not in _TABLES:
        _TABLES[T] = twiddle_table(T)
    e %= T
    q, r = divmod(e, T // 4)
    wr, wi = _TABLES[T][r]
    for _ in range(q):                  # moltiplicazione per -j: (a + jb)(-j) = b - ja
        wr, wi = wi, -wr
    return wr, wi


def rot(x, w):
    xr, xi = x
    wr, wi = w
    h = 1 << (TW_FRAC - 1)
    return ((xr * wr - xi * wi + h) >> TW_FRAC, (xr * wi + xi * wr + h) >> TW_FRAC)


def stage_plan(L):
    """elenco degli stadi attivi: ('I'|'II'|'MUL', D, T, r2mode, s) con s = farfalle fatte dopo lo stadio"""
    N = 1 << L
    plan = []
    s = 0
    for p, D, T in PAIRS:
        if p > 0 and 2 * D <= N // 2:              # BF2I attivo (ritardo 2D)
            s += 1
            plan.append(('I', 2 * D, None, False, s))
        if D <= N // 2:                            # BF2II attivo
            r2 = (D == N // 2)                     # primo stadio con L dispari
            s += 1
            plan.append(('II', D, None, r2, s))
            if T is not None:
                plan.append(('MUL', D, T, r2, s))
    return plan


def width_after(s):
    return 25 + s if s >= 1 else 24


def check_width(v, w, where):
    lim = 1 << (w - 1)
    for a in v:
        for c in a:
            if not (-lim <= c < lim):
                raise OverflowError("%s: %d fuori da %d bit" % (where, c, w))


def window_apply(x, win):
    h = 1 << (WIN_FRAC - 1)
    return [((a * w + h) >> WIN_FRAC, (b * w + h) >> WIN_FRAC) for (a, b), w in zip(x, win)]


def fft_stream(x, L, check=True):
    """x: lista di N tuple intere (I, Q) gia' finestrate. Ritorna il vettore in ordine di flusso
    (posizione j = X[bitrev(j)])."""
    N = 1 << L
    a = list(x)
    if check:
        check_width(a, 24, "ingresso")
    for kind, d, T, r2, s in stage_plan(L):
        if kind == 'II' and not r2:
            D = d
            for i in range(N):
                if i % (4 * D) >= 3 * D:
                    xr, xi = a[i]
                    a[i] = (xi, -xr)
        if kind in ('I', 'II'):
            for b in range(0, N, 2 * d):
                for n in range(d):
                    u, v = a[b + n], a[b + n + d]
                    a[b + n] = (u[0] + v[0], u[1] + v[1])
                    a[b + n + d] = (u[0] - v[0], u[1] - v[1])
            if check:
                check_width(a, width_after(s), "dopo stadio %s d=%d" % (kind, d))
        else:
            D = d
            for o in range(N):
                if r2:
                    k, n = (o // D) & 1, o % D
                    e = k * n * (T // (2 * D))
                else:
                    k1, k2, n3 = (o // (2 * D)) & 1, (o // D) & 1, o % D
                    e = n3 * (k1 + 2 * k2)
                a[o] = rot(a[o], twiddle(T, e))
            if check:
                check_width(a, width_after(s), "dopo MUL T=%d" % T)
    return a


def bitrev(j, L):
    r = 0
    for _ in range(L):
        r = (r << 1) | (j & 1)
        j >>= 1
    return r


def fft_model(x, L, win=None, inverse=False, check=True):
    """FFT (o IFFT non normalizzata) in ordine naturale. x: tuple intere a 24 bit."""
    N = 1 << L
    if win is not None:
        x = window_apply(x, win)
    if inverse:
        x = [(b, a) for a, b in x]
    s = fft_stream(x, L, check)
    out = [None] * N
    for j in range(N):
        out[bitrev(j, L)] = s[j]
    if inverse:
        out = [(b, a) for a, b in out]
    return out


def out_scale(v, sh):
    """uscita: arrotondamento e scorrimento a destra di sh bit, saturazione a 32 bit -> (valore, saturato)"""
    if sh:
        v = (v + (1 << (sh - 1))) >> sh
    if v > 0x7FFFFFFF:
        return 0x7FFFFFFF, True
    if v < -0x80000000:
        return -0x80000000, True
    return v, False


# ---------------- finestre (stesse formule del firmware) ----------------
def make_window(kind, N, beta=8.6):
    n = range(N)
    if kind == "rect":
        w = [1.0] * N
    elif kind == "hann":
        w = [0.5 - 0.5 * math.cos(2 * math.pi * k / N) for k in n]
    elif kind == "bh4":
        a = (0.35875, 0.48829, 0.14128, 0.01168)
        w = [a[0] - a[1] * math.cos(2 * math.pi * k / N) + a[2] * math.cos(4 * math.pi * k / N)
             - a[3] * math.cos(6 * math.pi * k / N) for k in n]
    elif kind == "flattop":
        a = (0.21557895, 0.41663158, 0.277263158, 0.083578947, 0.006947368)
        w = [a[0] - a[1] * math.cos(2 * math.pi * k / N) + a[2] * math.cos(4 * math.pi * k / N)
             - a[3] * math.cos(6 * math.pi * k / N) + a[4] * math.cos(8 * math.pi * k / N) for k in n]
    elif kind == "kaiser":
        def i0(z):
            s, t, k = 1.0, 1.0, 1
            while t > 1e-17 * s:
                t *= (z / (2 * k)) ** 2
                s += t
                k += 1
            return s
        w = [i0(beta * math.sqrt(max(0.0, 1 - (2 * k / N - 1) ** 2))) / i0(beta) for k in n]
    else:
        raise ValueError(kind)
    return [min(131071, max(0, int(round(v * 131072)))) for v in w]
