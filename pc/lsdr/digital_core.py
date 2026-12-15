"""Nucleo di modulazioni digitali, senza grafica: modulatori (per prove e per il futuro TX) e demodulatori a burst.

  PSK/QAM : BPSK, QPSK, 8PSK, 16QAM, 64QAM  (filtro adattato RRC, recupero clock Gardner, frequenza per potenza M-esima,
            fase NDA + anello decision-directed, costellazione, EVM, BER su PRBS con ricerca di rotazione e allineamento)
  FSK     : 2FSK, 4FSK, GFSK, GMSK (discriminatore, ricerca di clock a blocchi, soglie k-means, BER)
  OOK/ASK : inviluppo, ricerca di clock, soglie, BER; ook_pulses() per l'analisi a impulsi (433 MHz)

Tutto lavora su un buffer IQ complesso gia' centrato sul canale (frequenza residua entro +-baud/(2M) per PSK/QAM)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

import numpy as np
import scipy.signal as sg

MODS = ("bpsk", "qpsk", "8psk", "16qam", "64qam")
_POWM = {"bpsk": 2, "qpsk": 4, "8psk": 8, "16qam": 4, "64qam": 4}
_ROT = {"bpsk": 2, "qpsk": 4, "8psk": 8, "16qam": 4, "64qam": 4}      # ordine del gruppo di simmetria
_GRAY4 = (0, 1, 3, 2)                                                   # 4FSK: posizione (livello piu' basso = 0) -> etichetta


# ---------------------------------------------------------------- costellazioni e bit
def _gray(n):
    return n ^ (n >> 1)


def constellation(mod):
    """Punti (indice = etichetta, bit MSB per primo) a potenza media 1 e bit per simbolo."""
    mod = mod.lower()
    if mod == "bpsk":
        return np.array([1.0, -1.0], complex), 1
    if mod == "qpsk":
        pts = np.array([((1 - 2 * (k >> 1)) + 1j * (1 - 2 * (k & 1))) for k in range(4)]) / math.sqrt(2)
        return pts, 2
    if mod == "8psk":
        pts = np.zeros(8, complex)
        for k in range(8):
            pts[_gray(k)] = np.exp(2j * np.pi * k / 8)
        return pts, 3
    if mod in ("16qam", "64qam"):
        h = 2 if mod == "16qam" else 3
        L = 1 << h
        lev = np.zeros(L)
        for p in range(L):
            lev[_gray(p)] = 2 * p - (L - 1)
        pts = np.array([lev[k >> h] + 1j * lev[k & (L - 1)] for k in range(L * L)])
        return pts / math.sqrt(np.mean(np.abs(pts) ** 2)), 2 * h
    raise ValueError("modulazione sconosciuta: %s" % mod)


def map_bits(bits, mod):
    pts, bps = constellation(mod)
    b = np.asarray(bits, np.int64)
    b = b[: len(b) // bps * bps].reshape(-1, bps)
    return pts[(b << np.arange(bps - 1, -1, -1)).sum(1)]


def hard_decide(z, mod):
    """Indice dell'etichetta piu' vicina per ogni simbolo."""
    pts, _ = constellation(mod)
    z = np.asarray(z, complex)
    idx = np.empty(len(z), np.int64)
    for i in range(0, len(z), 20000):
        idx[i:i + 20000] = np.argmin(np.abs(z[i:i + 20000, None] - pts[None, :]) ** 2, axis=1)
    return idx


def labels_to_bits(idx, bps):
    idx = np.asarray(idx, np.int64)
    return ((idx[:, None] >> np.arange(bps - 1, -1, -1)) & 1).astype(np.uint8).ravel()


_PRBS_TAPS = {7: (7, 6), 9: (9, 5), 11: (11, 9), 15: (15, 14), 23: (23, 18), 31: (31, 28)}


def prbs(n, order=9, seed=1):
    """Sequenza PRBS (LFSR di Fibonacci), periodo 2**order - 1."""
    a, b = _PRBS_TAPS[order]
    mask = (1 << order) - 1
    s = seed & mask or 1
    out = np.empty(n, np.uint8)
    for i in range(n):
        bit = ((s >> (a - 1)) ^ (s >> (b - 1))) & 1
        out[i] = s & 1
        s = ((s << 1) | bit) & mask
    return out


def prbs_align(bits, order=9):
    """Cerca lo spostamento (e l'eventuale inversione) della PRBS che meglio combacia con 'bits'.
    Ritorna (ber, nerr, nbits, shift, invertito, sincronizzato)."""
    bits = np.asarray(bits, np.uint8)
    L = len(bits)
    P = (1 << order) - 1
    if L < 32:
        return 1.0, L, L, 0, False, False
    seq = prbs(P, order)
    pt = np.tile(seq, (L + P) // P + 2)[: L + P]
    r = 1.0 - 2.0 * bits
    p = 1.0 - 2.0 * pt
    n = 1 << int(math.ceil(math.log2(L + P)))
    corr = np.fft.irfft(np.fft.rfft(p, n) * np.conj(np.fft.rfft(r, n)), n)[:P]
    s = int(np.argmax(np.abs(corr)))
    inv = bool(corr[s] < 0)
    exp = pt[s:s + L] ^ (1 if inv else 0)
    nerr = int(np.sum(exp != bits))
    ber = nerr / L
    return ber, nerr, L, s, inv, ber < 0.25


# ---------------------------------------------------------------- filtri e modulatori
def rrc(beta, sps, span=10):
    """Radice di coseno rialzato a energia unitaria; 'sps' campioni per simbolo."""
    n = span * sps
    t = (np.arange(-n // 2, n // 2 + 1)) / sps
    h = np.zeros(len(t))
    for i, x in enumerate(t):
        if abs(x) < 1e-9:
            h[i] = 1 - beta + 4 * beta / np.pi
        elif beta > 0 and abs(abs(x) - 1 / (4 * beta)) < 1e-9:
            h[i] = beta / math.sqrt(2) * ((1 + 2 / np.pi) * math.sin(np.pi / (4 * beta)) + (1 - 2 / np.pi) * math.cos(np.pi / (4 * beta)))
        else:
            h[i] = (math.sin(np.pi * x * (1 - beta)) + 4 * beta * x * math.cos(np.pi * x * (1 + beta))) / (np.pi * x * (1 - (4 * beta * x) ** 2))
    return h / math.sqrt(np.sum(h ** 2))


def mod_linear(bits, mod, sps, beta=0.35, span=10):
    """Segnale PSK/QAM complesso a 'sps' campioni per simbolo, potenza media 1."""
    s = map_bits(bits, mod)
    up = np.zeros(len(s) * sps, complex)
    up[::sps] = s
    y = np.convolve(up, rrc(beta, sps, span))
    return y / math.sqrt(np.mean(np.abs(y) ** 2))


def _fsk_levels(bits, levels):
    bps = int(round(math.log2(levels)))
    b = np.asarray(bits, np.int64)
    b = b[: len(b) // bps * bps].reshape(-1, bps)
    lab = (b << np.arange(bps - 1, -1, -1)).sum(1)
    if levels == 2:
        pos = lab
    else:
        inv = np.zeros(4, np.int64)
        for p, l in enumerate(_GRAY4):
            inv[l] = p
        pos = inv[lab]
    return 2 * pos - (levels - 1)


def mod_fsk(bits, levels, baud, fs, dev_hz, bt=None):
    """2FSK/4FSK/GFSK/GMSK: 'dev_hz' = deviazione del simbolo piu' esterno; bt = prodotto BT gaussiano (None = rettangolare).
    GMSK: levels=2, dev_hz=baud/4, bt=0.3."""
    sps = fs / baud
    if abs(sps - round(sps)) > 1e-9:
        raise ValueError("fs/baud deve essere intero per il modulatore")
    sps = int(round(sps))
    lv = _fsk_levels(bits, levels) / (levels - 1)
    f = np.repeat(lv, sps) * dev_hz
    f = np.concatenate([np.zeros(4 * sps), f, np.zeros(4 * sps)])
    if bt:
        sg_t = math.sqrt(math.log(2)) / (2 * np.pi * bt) * sps
        k = np.arange(-int(4 * sg_t) - 1, int(4 * sg_t) + 2)
        g = np.exp(-k ** 2 / (2 * sg_t ** 2))
        f = np.convolve(f, g / g.sum(), "same")
    return np.exp(2j * np.pi * np.cumsum(f) / fs)


def mod_ook(bits, sps, low=0.0, rise=0.0):
    """OOK/ASK a due livelli ('low' = ampiezza dello zero); 'rise' = tempo di salita in campioni (media mobile)."""
    a = low + (1 - low) * np.repeat(np.asarray(bits, float), sps)
    a = np.concatenate([np.full(4 * sps, low), a, np.full(4 * sps, low)])
    if rise > 1:
        k = int(rise)
        a = np.convolve(a, np.ones(k) / k, "same")
    return a.astype(complex)


def awgn(x, snr_db, rng=None):
    """Aggiunge rumore bianco complesso: snr_db = rapporto potenza segnale / potenza rumore nella banda di campionamento."""
    rng = rng or np.random.default_rng()
    p = np.mean(np.abs(x) ** 2)
    pn = p / 10 ** (snr_db / 10)
    return x + math.sqrt(pn / 2) * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))


# ---------------------------------------------------------------- PSK/QAM
@dataclass
class LinResult:
    mod: str
    symbols: np.ndarray       # simboli equalizzati in fase (potenza media 1)
    bits: np.ndarray          # bit decisi (rotazione migliore se c'e' la PRBS)
    evm_pct: float
    evm_db: float
    cfo_hz: float             # offset di frequenza stimato rimosso
    timing_ppm: float
    ber: float | None = None
    nerr: int = 0
    nbits: int = 0
    rot_k: int = 0
    prbs_shift: int = 0
    sync: bool = False


def _loop_gains(bn, zeta=0.7071, kd=1.0):
    th = bn / (zeta + 1 / (4 * zeta))
    d = 1 + 2 * zeta * th + th * th
    return 4 * zeta * th / d / kd, 4 * th * th / d / kd


def _gardner(y, sps, bn, kd):
    """Recupero di clock Gardner con interpolazione cubica (Lagrange); ritorna (strobe, periodo medio in campioni)."""
    yl = y.tolist()
    n = len(yl)
    # banda di acquisizione che si restringe: 10x nei primi 100 simboli, 4x fino a 300, poi quella richiesta
    sched = ((100, _loop_gains(bn * 10, kd=kd)), (300, _loop_gains(bn * 4, kd=kd)), (1 << 60, _loop_gains(bn, kd=kd)))
    kp, ki = sched[0][1]
    kp *= sps
    ki *= sps

    def interp(t):
        i = int(t)
        mu = t - i
        a, b, c, d = yl[i - 1], yl[i], yl[i + 1], yl[i + 2]
        c1 = -a / 3 - b / 2 + c - d / 6
        c2 = a / 2 - b + c / 2
        c3 = -a / 6 + b / 2 - c / 2 + d / 6
        return ((c3 * mu + c2) * mu + c1) * mu + b

    t = 3.0 * sps
    integ = 0.0
    T = float(sps)
    prev = interp(t - sps)
    out, per = [], []
    while t < n - 3 - sps:
        s = interp(t)
        m = interp(t - 0.5 * T)
        e = ((s - prev) * m.conjugate()).real
        integ += ki * e
        integ = max(-0.2 * sps, min(0.2 * sps, integ))
        T = sps - (kp * e + integ)
        T = max(0.8 * sps, min(1.2 * sps, T))
        out.append(s)
        per.append(T)
        prev = s
        t += T
        if len(out) in (100, 300):
            kp, ki = (sched[1] if len(out) == 100 else sched[2])[1]
            kp *= sps
            ki *= sps
    return np.array(out, complex), float(np.mean(per[len(per) // 2:]))


def _peak_cfo(z, M, fs_z, lim):
    """Frequenza (Hz) della riga della potenza M-esima di z, entro |M f| <= lim (Hz)."""
    N = 1 << int(math.ceil(math.log2(max(len(z), 16) * 8)))
    F = np.abs(np.fft.fft(z ** M, N))
    f = np.fft.fftfreq(N, 1 / fs_z)
    mask = np.abs(f) <= lim
    F2 = np.where(mask, F, 0)
    k = int(np.argmax(F2))
    if F2[k] < 8 * np.median(F[mask]):
        return 0.0
    if 0 < k < N - 1:                               # interpolazione parabolica
        a, b, c = np.log(F[k - 1] + 1e-30), np.log(F[k] + 1e-30), np.log(F[(k + 1) % N] + 1e-30)
        k = k + 0.5 * (a - c) / (a - 2 * b + c + 1e-30)
    fk = k / N * fs_z if k < N / 2 else (k - N) / N * fs_z
    return fk / M


def demod_linear(iq, fs, baud, mod, beta=0.35, prbs_order=9, bn_timing=0.002, bn_carrier=0.01, skip=24):
    """Demodula un burst PSK/QAM. Se prbs_order e' un intero calcola il BER contro la PRBS (con rotazione e allineamento)."""
    mod = mod.lower()
    M = _POWM[mod]
    pts, bps = constellation(mod)
    x = np.asarray(iq, np.complex128)
    sps = 4
    fr = Fraction(sps * baud / fs).limit_denominator(4000)
    if fr != 1:
        x = sg.resample_poly(x, fr.numerator, fr.denominator)
    fs4 = sps * baud
    y = sg.fftconvolve(x, rrc(beta, sps, 10), "same")
    y /= math.sqrt(np.mean(np.abs(y) ** 2))
    # frequenza grossolana (campioni a 4 sps) e correzione
    seg = y[: 1 << 16]
    f1 = _peak_cfo(seg, M, fs4, 0.5 * baud)
    nidx = np.arange(len(y))
    y = y * np.exp(-2j * np.pi * f1 * nidx / fs4)
    z, T = _gardner(y, sps, bn_timing, 1.0)
    z = z / math.sqrt(np.mean(np.abs(z) ** 2))
    # frequenza fine sui simboli e fase iniziale NDA
    f2 = _peak_cfo(z, M, baud, 0.5 * baud) if len(z) > 64 else 0.0
    z = z * np.exp(-2j * np.pi * f2 * np.arange(len(z)) / baud)
    th0 = (np.angle(np.mean(z ** M)) - np.angle(np.mean(pts ** M))) / M
    # anello di fase decision-directed (secondo ordine)
    kp, ki = _loop_gains(bn_carrier * 3)
    th, om = th0, 0.0
    zl = z.tolist()
    ptl = pts.tolist()
    out = np.empty(len(zl), complex)
    for i, v in enumerate(zl):
        if i == 150:
            kp, ki = _loop_gains(bn_carrier)
        r = v * complex(math.cos(-th), math.sin(-th))
        d = min(ptl, key=lambda p: (r.real - p.real) ** 2 + (r.imag - p.imag) ** 2)
        e = math.atan2((r * d.conjugate()).imag, (r * d.conjugate()).real) if abs(d) > 1e-9 else 0.0
        om += ki * e
        th += om + kp * e
        out[i] = r
    z = out
    # taglia teste e code senza segnale (silenzio prima/dopo il burst) e i bordi del filtro
    pw = np.convolve(np.abs(z) ** 2, np.ones(8) / 8, "same")
    act = np.flatnonzero(pw > 0.25 * np.median(pw))
    i0, i1 = (int(act[0]) + 8, int(act[-1]) - 8) if len(act) > 40 else (0, len(z))
    i0, i1 = max(i0, skip), min(i1, len(z) - skip)
    zt = z[i0:i1] if i1 - i0 > 16 else z
    idx = hard_decide(zt, mod)
    d = pts[idx]
    ev = math.sqrt(np.mean(np.abs(zt - d) ** 2) / np.mean(np.abs(d) ** 2))
    res = LinResult(mod, zt, labels_to_bits(idx, bps), 100 * ev, 20 * math.log10(max(ev, 1e-9)), f1 + f2 * baud / baud,
                    (T / sps - 1) * 1e6)
    if prbs_order:
        best = None
        for k in range(_ROT[mod]):
            zr = zt * np.exp(2j * np.pi * k / _ROT[mod])
            bits = labels_to_bits(hard_decide(zr, mod), bps)
            ber, nerr, nb, sh, inv, ok = prbs_align(bits, prbs_order)
            if best is None or ber < best[0]:
                best = (ber, nerr, nb, sh, inv, ok, k, bits)
        res.ber, res.nerr, res.nbits, res.prbs_shift, _inv, res.sync, res.rot_k, res.bits = (
            best[0], best[1], best[2], best[3], best[4], best[5], best[6], best[7])
    return res


# ---------------------------------------------------------------- FSK / OOK
def _fir_lp(fs, cutoff):
    cutoff = min(cutoff, 0.45 * fs)
    nt = int(min(max(3 * fs / cutoff, 15), 801)) | 1
    return sg.firwin(nt, cutoff, fs=fs, window=("kaiser", 8.0))


def _kmeans1d(s, k, iters=12):
    c = np.quantile(s, (np.arange(k) + 0.5) / k)
    for _ in range(iters):
        a = np.argmin(np.abs(s[:, None] - c[None, :]), axis=1)
        for j in range(k):
            if np.any(a == j):
                c[j] = s[a == j].mean()
        c.sort()
    return c


def _eye_strobes(x, sps, center=0.0, block=128, step=0.25, track=1.0):
    """Campiona 'x' (reale, 'sps' campioni per simbolo) scegliendo a blocchi la fase che massimizza |x - center|."""
    n = len(x)
    xa = np.abs(x - center)
    idx = np.arange(n)
    nsym = int((n - 2 * sps) // sps) - 1
    if nsym < 8:
        return np.zeros(0)
    m0 = min(nsym, 512)
    cand = np.arange(0.0, sps, step)
    sc = [np.mean(np.interp(c + sps * np.arange(m0), idx, xa)) for c in cand]
    ph = cand[int(np.argmax(sc))] + sps          # parte dal secondo simbolo
    out = []
    for b0 in range(0, nsym, block):
        m = min(block, nsym - b0)
        i = b0 + np.arange(m)
        best, bph = -1.0, ph
        for dph in np.arange(-track, track + 1e-9, step):
            pos = ph + dph + sps * i
            if pos[-1] >= n - 1:
                continue
            v = np.mean(np.interp(pos, idx, xa))
            if v > best:
                best, bph = v, ph + dph
        ph = bph
        pos = ph + sps * i
        pos = pos[pos < n - 1]
        out.append(np.interp(pos, idx, x))
    return np.concatenate(out)


@dataclass
class SlicerResult:
    kind: str
    bits: np.ndarray
    soft: np.ndarray                 # valori ai punti di campionamento (Hz per FSK, ampiezza per OOK)
    centers: np.ndarray              # livelli stimati
    offset_hz: float = 0.0
    dev_hz: float = 0.0
    ber: float | None = None
    nerr: int = 0
    nbits: int = 0
    prbs_shift: int = 0
    sync: bool = False


def _bits_from_levels(s, centers, kind):
    k = len(centers)
    thr = (centers[:-1] + centers[1:]) / 2
    pos = np.searchsorted(thr, s)
    if k == 2:
        return pos.astype(np.uint8)
    lab = np.array(_GRAY4)[pos]
    return labels_to_bits(lab, 2)


def _finish(res, prbs_order, skip=16):
    if prbs_order and len(res.bits) > 64:
        b = res.bits[skip:len(res.bits) - skip]
        res.ber, res.nerr, res.nbits, res.prbs_shift, _inv, res.sync = prbs_align(b, prbs_order)
    return res


def demod_fsk(iq, fs, baud, levels=2, chan_bw=None, prbs_order=9):
    """2FSK/4FSK/GFSK/GMSK: discriminatore, filtro, clock a blocchi, soglie k-means."""
    x = np.asarray(iq, np.complex128)
    n = np.arange(len(x))
    f0 = np.angle(np.sum(x[1:] * np.conj(x[:-1]))) * fs / (2 * np.pi)           # frequenza media = centro canale
    x = x * np.exp(-2j * np.pi * f0 * n / fs)
    bw = chan_bw or 2.5 * baud
    x = sg.fftconvolve(x, _fir_lp(fs, bw / 2), "same")
    d = np.angle(x[1:] * np.conj(x[:-1])) * fs / (2 * np.pi)
    d = sg.fftconvolve(d, _fir_lp(fs, 0.75 * baud), "same")
    sps_w = 8
    fr = Fraction(sps_w * baud / fs).limit_denominator(4000)
    if fr != 1:
        d = sg.resample_poly(d, fr.numerator, fr.denominator)
    s0 = _eye_strobes(d, sps_w, center=0.0)
    c = _kmeans1d(s0, levels)
    mid = (c[0] + c[-1]) / 2
    s = _eye_strobes(d, sps_w, center=mid)
    c = _kmeans1d(s, levels)
    res = SlicerResult("fsk%d" % levels, _bits_from_levels(s, c, "fsk"), s, c, f0 + mid, (c[-1] - c[0]) / 2)
    return _finish(res, prbs_order)


def demod_ook(iq, fs, baud, levels=2, prbs_order=9, bw_factor=0.9):
    """OOK/ASK: inviluppo, filtro, clock a blocchi, soglie k-means."""
    e = np.abs(np.asarray(iq, np.complex128))
    e = sg.fftconvolve(e, _fir_lp(fs, bw_factor * baud), "same")
    sps_w = 8
    fr = Fraction(sps_w * baud / fs).limit_denominator(4000)
    if fr != 1:
        e = sg.resample_poly(e, fr.numerator, fr.denominator)
    s0 = _eye_strobes(e, sps_w, center=float(np.mean([np.percentile(e, 5), np.percentile(e, 95)])))
    c = _kmeans1d(s0, levels)
    s = _eye_strobes(e, sps_w, center=(c[0] + c[-1]) / 2)
    c = _kmeans1d(s, levels)
    res = SlicerResult("ask%d" % levels, _bits_from_levels(s, c, "ask"), s, c)
    return _finish(res, prbs_order)


def ook_pulses(iq, fs, lpf_hz=None, hyst=0.15):
    """Impulsi OOK per l'analisi di telecomandi/sensori: [(livello 0/1, durata in microsecondi), ...]
    con soglia a meta' tra i percentili 5 e 95 dell'inviluppo e isteresi relativa 'hyst'."""
    e = np.abs(np.asarray(iq, np.complex128))
    if lpf_hz:
        e = sg.fftconvolve(e, _fir_lp(fs, lpf_hz), "same")
    lo, hi = np.percentile(e, 5), np.percentile(e, 95)
    if hi - lo < 1e-12:
        return []
    t_hi = lo + (0.5 + hyst / 2) * (hi - lo)
    t_lo = lo + (0.5 - hyst / 2) * (hi - lo)
    st = 1 if e[0] > (lo + hi) / 2 else 0
    sw = np.empty(len(e), np.int8)
    for i, v in enumerate(e):                       # isteresi (ciclo semplice, buffer corti)
        if st == 0 and v > t_hi:
            st = 1
        elif st == 1 and v < t_lo:
            st = 0
        sw[i] = st
    ch = np.flatnonzero(np.diff(sw)) + 1
    edges = np.concatenate([[0], ch, [len(sw)]])
    return [(int(sw[a]), float((b - a) * 1e6 / fs)) for a, b in zip(edges[:-1], edges[1:])]
