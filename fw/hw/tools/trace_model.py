#!/usr/bin/env python3
"""trace_model.py - modello bit-exact dell'elaborazione delle tracce dopo l'FFT (rtl/lsdr_fft_trace.v).

Per ogni bin (I, Q a 32 bit dopo scala e saturazione dell'FFT):
  potenza  P = I^2 + Q^2 in virgola mobile {E[6:0], M[23:0]}: valore = M * 2^(E-24), M in [2^23, 2^24),
           E = 0 -> zero. Calcolo: normalizzazione di |I|, |Q| sul maggiore, 17 bit significativi, quadrati.
  dB       L = 10 log10(valore) in unita' di 2^-24 dB (32 bit senza segno): (E-1) * 10log10(2) + tabella
           di 10log10(M / 2^23) a 2048 intervalli con interpolazione lineare.
  modi     0 live, 1 max hold, 2 min hold, 3 media di potenza (lineare, in virgola mobile),
           4 media logaritmica (in dB). Medie: S += (X - S) / m, m = min(n, K), n = blocchi dalla ripartenza;
           peso 1/m come mantissa a 17 bit e scorrimento. m = 1 -> sovrascrittura.
  uscita   16 bit = round(L / 2^16): dB in unita' di 1/256 dB.
Stop a K: dopo K blocchi la traccia si ferma (nessun aggiornamento e nessuna pubblicazione).
"""
import math

LOG_N = 2048                                   # intervalli della tabella di 10log10(1 + u)
TV = [int(math.floor(10 * math.log10(1 + k / LOG_N) * 2**24 + 0.5)) for k in range(LOG_N + 1)]
TS = [TV[k + 1] - TV[k] for k in range(LOG_N)]
TV = TV[:LOG_N]
C30 = int(math.floor(10 * math.log10(2) * 2**30 + 0.5))   # 10log10(2) in unita' di 2^-30 dB

MODE_LIVE, MODE_MAX, MODE_MIN, MODE_PAVG, MODE_LAVG = range(5)
MODE_NAMES = ["live", "max hold", "min hold", "media di potenza", "media logaritmica"]


def power_float(re, im):
    """(E, M) della potenza di un bin; re, im interi a 32 bit con segno."""
    ar, ai = abs(re), abs(im)
    o = ar | ai
    if o == 0:
        return 0, 0
    sh = 32 - o.bit_length()
    xr = (ar << sh) >> 15
    xi = (ai << sh) >> 15
    s = xr * xr + xi * xi                      # [2^32, 2^35)
    t = s.bit_length() - 1
    return t + 31 - 2 * sh, s >> (t - 23)


def fpack(e, m):
    return (e << 24) | m


def funpack(v):
    return (v >> 24) & 0x7F, v & 0xFFFFFF


def log_db(e, m):
    """10log10 del valore in virgola mobile, in unita' di 2^-24 dB."""
    if e == 0:
        return 0
    i = (m >> 12) & 0x7FF
    f = m & 0xFFF
    return (((e - 1) * C30 + 32) >> 6) + TV[i] + ((TS[i] * f + 2048) >> 12)


def out16(l):
    return min((l + 32768) >> 16, 65535)


def weight(m):
    """peso 1/m: (mantissa Ma, scorrimento sh) con 1/m ~ Ma * 2^-sh."""
    p = m.bit_length() - 1
    return ((1 << (p + 17)) // m + 1) >> 1, p + 16


def avg_float(s, p, ma, sh):
    """S + (P - S) * Ma * 2^-sh in virgola mobile (s, p impacchettati)."""
    es, ms = funpack(s)
    ep, mp = funpack(p)
    emax = max(es, ep)
    x = ((ms << 8) >> (emax - es)) if emax - es < 32 else 0
    y = ((mp << 8) >> (emax - ep)) if emax - ep < 32 else 0
    r = (ma * (y - x) + (1 << (sh - 1))) >> sh
    R = x + r
    if R <= 0:
        return 0
    t = R.bit_length() - 1
    if t > 23:
        m2 = (R + (1 << (t - 24))) >> (t - 23)
        if m2 >> 24:
            m2 >>= 1
            t += 1
    else:
        m2 = R << (23 - t)
    e2 = emax + t - 31
    if e2 <= 0:
        return 0
    return fpack(e2, m2)


def avg_log(s, l, ma, sh):
    return s + ((ma * (l - s) + (1 << (sh - 1))) >> sh)


class Trace:
    """Stato della traccia: chiamare restart() e poi block() per ogni blocco FFT nell'ordine di uscita."""

    def __init__(self, n_bins):
        self.N = n_bins
        self.state = [0] * n_bins
        self.restart(MODE_LIVE, 1, False)

    def restart(self, mode, K, stop):
        self.mode, self.K, self.stop = mode, max(1, K), stop
        self.n, self.done = 0, False

    def block(self, bins):
        """bins: lista di (I, Q) in ordine naturale. Ritorna la traccia (16 bit per bin) o None se fermata."""
        if self.done:
            return None
        if self.stop and self.n == self.K:
            self.done = True
            return None
        self.n = min(self.n + 1, self.K)
        m = self.n
        ma, sh = weight(m)
        out = []
        for k, (re, im) in enumerate(bins):
            pe, pm = power_float(re, im)
            p = fpack(pe, pm)
            s = self.state[k]
            if self.mode == MODE_LAVG:
                l = log_db(pe, pm)
                s = l if m == 1 else avg_log(s, l, ma, sh)
                self.state[k] = s
                out.append(out16(s))
                continue
            if m == 1 or self.mode == MODE_LIVE:
                s = p
            elif self.mode == MODE_MAX:
                s = p if p > s else s
            elif self.mode == MODE_MIN:
                s = p if p < s else s
            else:
                s = avg_float(s, p, ma, sh)
            self.state[k] = s
            out.append(out16(log_db(*funpack(s))))
        return out


def write_roms(path_v, path_s):
    with open(path_v, "w") as f:
        for v in TV:
            f.write("%07X\n" % v)
    with open(path_s, "w") as f:
        for v in TS:
            f.write("%04X\n" % v)


if __name__ == "__main__":
    import os, random
    here = os.path.dirname(os.path.abspath(__file__))
    rtl = os.path.join(here, "..", "rtl")
    write_roms(os.path.join(rtl, "lsdr_fft_trlog_v.mem"), os.path.join(rtl, "lsdr_fft_trlog_s.mem"))
    # autoverifica: precisione di potenza, dB e medie rispetto al calcolo esatto
    rnd = random.Random(1)
    worst_p = worst_l = 0.0
    for _ in range(200000):
        b = rnd.randint(0, 31)
        re = rnd.randint(-(1 << b), (1 << b) - 1) if b else rnd.randint(-1, 1)
        im = rnd.randint(-(1 << b), (1 << b) - 1) if b else rnd.randint(-1, 1)
        P = re * re + im * im
        e, m = power_float(re, im)
        if P == 0:
            assert e == 0
            continue
        v = m * 2.0 ** (e - 24)
        worst_p = max(worst_p, abs(10 * math.log10(v / P)))
        worst_l = max(worst_l, abs(log_db(e, m) / 2**24 - 10 * math.log10(v)))
    print("errore potenza max %.2e dB, errore conversione dB max %.2e dB" % (worst_p, worst_l))
    print("max TS %d, C30 %d, max L %d" % (max(TS), C30, log_db(65, (1 << 24) - 1)))
    # media di potenza di rumore: confronto con la media esatta
    for K in (1, 4, 100, 4096, 65535):
        tr = Trace(1)
        tr.restart(MODE_PAVG, K, False)
        exact = 0.0
        nblk = min(3 * K, 20000)
        for n in range(1, nblk + 1):
            re = int(rnd.gauss(0, 1e6)); im = int(rnd.gauss(0, 1e6))
            tr.block([(re, im)])
            m = min(n, K)
            exact += (re * re + im * im - exact) / m
        e, mm = funpack(tr.state[0])
        print("K=%5d dopo %5d blocchi: errore media di potenza %.2e dB" %
              (K, nblk, 10 * math.log10(mm * 2.0 ** (e - 24) / exact)))
