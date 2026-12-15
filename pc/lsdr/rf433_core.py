"""Telecomandi e sensori a 433 MHz, senza grafica: dagli impulsi OOK (digital_core.ook_pulses) ai pacchetti, alla
modulazione (PWM, PPM, Manchester), ai bit e a qualche protocollo noto (EV1527/PT2262 a 24 bit).
L'analisi e' generica: per un protocollo nuovo basta guardare tempo base, modulazione e bit, poi aggiungere un decoder."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

import digital_core as DG


@dataclass
class Packet:
    pulses: list                         # [(livello, durata_us)]
    mod: str = "?"                       # PWM | PPM | MANCHESTER | ?
    T_us: float = 0.0                    # tempo base (impulso corto)
    ratio: float = 0.0                   # lungo / corto
    bits: str = ""
    sync_us: float = 0.0
    proto: str = ""
    fields: dict = field(default_factory=dict)
    note: str = ""

    @property
    def hex(self) -> str:
        b = self.bits + "0" * (-len(self.bits) % 4)
        return "%0*X" % (len(b) // 4, int(b, 2)) if b else ""


def split_packets(pulses, gap_us=3000.0, min_pulses=8):
    """Divide la sequenza di impulsi dove il livello basso dura piu' di gap_us."""
    out, cur = [], []
    for lv, d in pulses:
        if lv == 0 and d > gap_us:
            if len(cur) >= min_pulses:
                out.append(cur)
            cur = []
        else:
            cur.append((lv, d))
    if len(cur) >= min_pulses:
        out.append(cur)
    return [[p for p in c] for c in out]


def _two_clusters(v):
    """Centri dei due gruppi di durate (media su scala logaritmica) e rapporto; None se non c'e' separazione."""
    v = np.asarray(v, float)
    if len(v) < 2:
        return None
    c = DG._kmeans1d(np.log(v), 2)
    lo, hi = np.exp(c[0]), np.exp(c[1])
    return lo, hi, hi / lo


def _pairs(pulses):
    """Coppie (alto, basso). L'ultimo alto senza basso (sincronismo del pacchetto dopo o impulso di stop) si scarta."""
    p = list(pulses)
    while p and p[0][0] == 0:
        p = p[1:]
    pairs = []
    i = 0
    while i + 1 < len(p):
        if p[i][0] == 1 and p[i + 1][0] == 0:
            pairs.append((p[i][1], p[i + 1][1]))
            i += 2
        else:
            i += 1
    return pairs


def analyze_packet(pulses) -> Packet:
    pk = Packet(list(pulses))
    pr = _pairs(pulses)
    if len(pr) < 6:
        pk.note = "troppo corto"
        return pk
    period = np.array([min(h + l, 1e8) for h, l in pr])
    med = float(np.median(period))
    # sincronismo: una coppia con periodo molto piu' lungo della mediana (all'inizio o in fondo)
    data = list(pr)
    if period[0] > 3 * med:
        pk.sync_us = float(period[0])
        data = data[1:]
    elif period[-1] > 3 * med:
        pk.sync_us = float(period[-1])
        data = data[:-1]
    if len(data) < 4:
        pk.note = "dati insufficienti"
        return pk
    h = np.array([a for a, _ in data])
    l = np.array([b for _, b in data])
    per = h + l
    cv_per = float(np.std(per) / np.mean(per))
    ch, cl = _two_clusters(h), _two_clusters(l)
    bim_h = ch is not None and ch[2] > 1.6
    bim_l = cl is not None and cl[2] > 1.6
    if bim_h and cv_per < 0.18:                         # periodo costante, alto variabile: PWM
        pk.mod, pk.T_us, pk.ratio = "PWM", float(ch[0]), float(ch[2])
        thr = np.sqrt(ch[0] * ch[1])
        pk.bits = "".join("1" if x > thr else "0" for x in h)
    elif bim_l and not bim_h:                           # alto costante, distanza variabile: PPM
        pk.mod, pk.T_us, pk.ratio = "PPM", float(cl[0]), float(cl[2])
        thr = np.sqrt(cl[0] * cl[1])
        pk.bits = "".join("1" if x > thr else "0" for x in l)
    else:                                               # durate multiple di T: Manchester
        allv = np.array([d for _, d in pulses if d < 1e8])
        c = _two_clusters(allv)
        if c is not None and 1.6 < c[2] < 2.6:
            T = float(c[0])
            pk.mod, pk.T_us = "MANCHESTER", T
            pk.bits = manchester_bits(pulses, T)
        else:
            pk.note = "modulazione non riconosciuta"
    if pk.bits:
        _identify(pk)
    return pk


def manchester_bits(pulses, T, one_is_high_first=True) -> str:
    """Mezzi bit dalle durate (multipli di T), poi coppie: alto->basso = 1 (o l'inverso)."""
    half = []
    for lv, d in pulses:
        if d > 1e8:
            continue
        n = max(1, int(round(d / T)))
        half += [lv] * n
    # trova la fase giusta: scegli quella con meno coppie 00/11
    best = None
    for ph in (0, 1):
        pr = list(zip(half[ph::2], half[ph + 1::2]))
        bad = sum(1 for a, b in pr if a == b)
        if best is None or bad < best[0]:
            best = (bad, pr)
    out = []
    for a, b in best[1]:
        if a == b:
            break
        out.append("1" if (a == 1) == one_is_high_first else "0")
    return "".join(out)


def _identify(pk: Packet):
    b = pk.bits
    if pk.mod == "PWM" and len(b) == 24 and pk.ratio and 2.4 < pk.ratio < 3.8:
        pk.proto = "EV1527/PT2262"
        pk.fields = {"indirizzo": "%05X" % int(b[:20], 2), "dati": "%X" % int(b[20:], 2), "tasti": b[20:]}


def analyze_pulses(pulses, gap_us=3000.0):
    """Analizza una sequenza di impulsi: pacchetti, ripetizioni uguali, modulazione, bit, protocollo."""
    pks = [analyze_packet(p) for p in split_packets(pulses, gap_us)]
    groups: dict[str, list[Packet]] = {}
    for p in pks:
        if p.bits:
            groups.setdefault(p.bits, []).append(p)
    return pks, {k: len(v) for k, v in groups.items()}


def analyze_iq(iq, fs, lpf_hz=None, gap_us=3000.0):
    """Da un buffer IQ (gia' al centro del canale): impulsi, pacchetti e riepilogo."""
    pulses = DG.ook_pulses(iq, fs, lpf_hz or min(0.2 * fs, 60e3))
    return analyze_pulses(pulses, gap_us), pulses


# ---------------------------------------------------------------- generatori per le prove
def gen_ev1527(addr20: int, data4: int, T_us=350.0, repeats=4):
    """Pacchetti ripetuti come nei telecomandi veri: sincronismo (T alto, 31 T basso), 24 bit, e subito il
    sincronismo del pacchetto dopo (l'ultimo termina con un sincronismo e una pausa)."""
    bits = format(addr20, "020b") + format(data4, "04b")
    p = []
    for r in range(repeats):
        p += [(1, T_us), (0, 31 * T_us)]
        for c in bits:
            p += [(1, 3 * T_us), (0, T_us)] if c == "1" else [(1, T_us), (0, 3 * T_us)]
    p += [(1, T_us), (0, 31 * T_us)]
    return p


def gen_ppm(bits: str, short_us=500.0, long_us=1500.0, pulse_us=300.0, sync_us=8000.0, repeats=3):
    p = []
    for r in range(repeats):
        p += [(1, pulse_us), (0, sync_us)]
        for c in bits:
            p += [(1, pulse_us), (0, long_us if c == "1" else short_us)]
    p += [(1, pulse_us), (0, sync_us)]                # impulso di stop e pausa
    return p


def gen_manchester(bits: str, T_us=500.0, repeats=3, gap_us=9000.0, one_is_high_first=True):
    p = []
    for r in range(repeats):
        seq = []
        for c in bits:
            hi_first = (c == "1") == one_is_high_first
            seq += [1, 0] if hi_first else [0, 1]
        seq = [1, 0, 1, 0] + seq       # breve preambolo
        for lv in seq:
            if p and p[-1][0] == lv:
                p[-1] = (lv, p[-1][1] + T_us)
            else:
                p.append((lv, T_us))
        p.append((0, gap_us))
    return p


def pulses_to_iq(pulses, fs, amp=1.0, noise_db=None, rng=None, lead_us=500.0):
    rng = rng or np.random.default_rng()
    x = [np.zeros(int(lead_us * 1e-6 * fs))]
    for lv, d in pulses:
        x.append(np.full(max(1, int(round(d * 1e-6 * fs))), amp * lv, float))
    x.append(np.zeros(int(lead_us * 1e-6 * fs)))
    x = np.concatenate(x).astype(complex) * np.exp(1j * rng.uniform(0, 6.28))
    if noise_db is not None:
        pn = amp ** 2 / 10 ** (noise_db / 10)
        x = x + np.sqrt(pn / 2) * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))
    return x
