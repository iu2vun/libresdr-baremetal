"""ADS-B / Mode S a 1090 MHz, senza grafica: demodulazione PPM a 1 Mbit/s dall'inviluppo, CRC24 con correzione di 1 bit,
decodifica DF17/18 (identificazione, posizione CPR globale e locale, quota, velocita'), DF11 e tracker degli aerei.
Funziona con qualunque fs >= 2 MS/s (l'inviluppo viene portato a 8 MS/s)."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np
import scipy.signal as sg

GEN = 0x1FFF409
CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ#####_###############0123456789######"
WORK_FS = 8e6
_PRE = (0, 8, 28, 36)                                          # inizio degli impulsi del preambolo (campioni a 8 MS/s)
_GAP = (4, 12, 16, 20, 24, 32, 40, 44, 48, 52, 56, 60)         # finestre di 4 campioni sicuramente vuote


# ---------------------------------------------------------------- CRC
def crc24(value: int, nbits: int) -> int:
    """Resto della divisione per il generatore Mode S: 0 se il messaggio (con la sua parita') e' valido."""
    for i in range(nbits - 1, 23, -1):
        if (value >> i) & 1:
            value ^= GEN << (i - 24)
    return value & 0xFFFFFF


def make_frame(first_bits: int, nbits: int = 112) -> int:
    """Aggiunge la parita' a un messaggio senza gli ultimi 24 bit (primi nbits-24 bit in 'first_bits')."""
    v = first_bits << 24
    return v | crc24(v, nbits)


_SYND = {}
for _b in range(112):
    _SYND[crc24(1 << _b, 112)] = _b


def fix_single_bit(value: int):
    """Correzione di un solo bit sbagliato in un messaggio da 112 bit: (valore, bit corretto | None) o (None, None)."""
    s = crc24(value, 112)
    if s == 0:
        return value, None
    b = _SYND.get(s)
    if b is None:
        return None, None
    return value ^ (1 << b), b


def hexs(value: int, nbits: int) -> str:
    return "%0*X" % (nbits // 4, value)


# ---------------------------------------------------------------- decodifica dei messaggi
def _bits(value: int, nbits: int, a: int, b: int) -> int:
    """Bit a..b-1 (0 = il primo) del messaggio da nbits bit."""
    return (value >> (nbits - b)) & ((1 << (b - a)) - 1)


def nl(lat: float) -> int:
    lat = abs(lat)
    if lat < 1e-9:
        return 59
    if abs(lat - 87.0) < 1e-9:
        return 2
    if lat > 87.0:
        return 1
    a = 1 - math.cos(math.pi / 30.0)                            # 2*NZ = 30
    b = math.cos(math.pi / 180.0 * lat) ** 2
    return int(math.floor(2 * math.pi / math.acos(1 - a / b)))


def cpr_global(lat_e, lon_e, lat_o, lon_o, last_even: bool):
    """Posizione da una coppia pari/dispari (valori CPR a 17 bit); None se la coppia attraversa zone diverse."""
    l0, l1 = lat_e / 131072.0, lat_o / 131072.0
    j = math.floor(59 * l0 - 60 * l1 + 0.5)
    la_e = (360.0 / 60) * ((j % 60) + l0)
    la_o = (360.0 / 59) * ((j % 59) + l1)
    if la_e >= 270:
        la_e -= 360
    if la_o >= 270:
        la_o -= 360
    if nl(la_e) != nl(la_o):
        return None
    if last_even:
        ni = max(nl(la_e), 1)
        m = math.floor(lon_e / 131072.0 * (nl(la_e) - 1) - lon_o / 131072.0 * nl(la_e) + 0.5)
        lon = (360.0 / ni) * ((m % ni) + lon_e / 131072.0)
        lat = la_e
    else:
        ni = max(nl(la_o) - 1, 1)
        m = math.floor(lon_e / 131072.0 * (nl(la_o) - 1) - lon_o / 131072.0 * nl(la_o) + 0.5)
        lon = (360.0 / ni) * ((m % ni) + lon_o / 131072.0)
        lat = la_o
    if lon >= 180:
        lon -= 360
    return lat, lon


def cpr_local(lat_c, lon_c, odd: bool, ref_lat, ref_lon):
    """Posizione da un solo messaggio e da un riferimento a meno di ~180 NM."""
    dlat = 360.0 / (59 if odd else 60)
    lc = lat_c / 131072.0
    j = math.floor(ref_lat / dlat) + math.floor(0.5 + ((ref_lat % dlat) / dlat) - lc)
    lat = dlat * (j + lc)
    ni = max(nl(lat) - (1 if odd else 0), 1)
    dlon = 360.0 / ni
    xc = lon_c / 131072.0
    m = math.floor(ref_lon / dlon) + math.floor(0.5 + ((ref_lon % dlon) / dlon) - xc)
    lon = dlon * (m + xc)
    return lat, lon


def decode_frame(value: int, nbits: int = 112) -> dict:
    """Decodifica un messaggio gia' verificato. Campi: df, icao, e (per DF17/18) tc e i valori del tipo."""
    df = _bits(value, nbits, 0, 5)
    d = {"df": df, "nbits": nbits, "hex": hexs(value, nbits)}
    if df == 11:
        d["icao"] = "%06X" % _bits(value, nbits, 8, 32)
        d["ca"] = _bits(value, nbits, 5, 8)
        return d
    if df not in (17, 18) or nbits != 112:
        return d
    d["icao"] = "%06X" % _bits(value, nbits, 8, 32)
    me = _bits(value, nbits, 32, 88)
    tc = _bits(me, 56, 0, 5)
    d["tc"] = tc
    if 1 <= tc <= 4:
        d["kind"] = "ident"
        d["category"] = _bits(me, 56, 5, 8)
        d["callsign"] = "".join(CHARSET[_bits(me, 56, 8 + 6 * k, 14 + 6 * k)] for k in range(8)).replace("_", " ").strip()
    elif 9 <= tc <= 18 or 20 <= tc <= 22:
        d["kind"] = "pos"
        ac = _bits(me, 56, 8, 20)
        if tc <= 18:
            if ac & 0x10:                                        # bit Q: passi da 25 ft
                n = ((ac >> 5) << 4) | (ac & 0xF)
                d["alt_ft"] = n * 25 - 1000
            d["alt_type"] = "baro"
        else:
            d["alt_m"] = ac
            d["alt_type"] = "gnss"
        d["odd"] = bool(_bits(me, 56, 21, 22))
        d["lat_cpr"] = _bits(me, 56, 22, 39)
        d["lon_cpr"] = _bits(me, 56, 39, 56)
    elif tc == 19:
        d["kind"] = "vel"
        st = _bits(me, 56, 5, 8)
        d["subtype"] = st
        if st in (1, 2):
            k = 4 if st == 2 else 1
            vew = _bits(me, 56, 14, 24)
            vns = _bits(me, 56, 25, 35)
            if vew and vns:
                vx = (vew - 1) * k * (-1 if _bits(me, 56, 13, 14) else 1)
                vy = (vns - 1) * k * (-1 if _bits(me, 56, 24, 25) else 1)
                d["speed_kt"] = math.hypot(vx, vy)
                d["heading"] = math.degrees(math.atan2(vx, vy)) % 360
            vr = _bits(me, 56, 37, 46)
            if vr:
                d["vrate_fpm"] = (vr - 1) * 64 * (-1 if _bits(me, 56, 36, 37) else 1)
        elif st in (3, 4):
            if _bits(me, 56, 13, 14):
                d["heading"] = _bits(me, 56, 14, 24) * 360.0 / 1024
            d["airspeed_kt"] = _bits(me, 56, 25, 35)
    else:
        d["kind"] = "other"
    return d


def make_ident(icao: int, callsign: str, category: int = 0, tc: int = 4) -> int:
    cs = callsign.upper().ljust(8, "_")[:8]
    me = (tc << 51) | (category << 48)
    for k, ch in enumerate(cs):
        me |= (CHARSET.index(ch if ch != " " else "_") & 0x3F) << (42 - 6 * k)
    return make_frame((17 << 83) | (5 << 80) | (icao << 56) | me, 112)


# ---------------------------------------------------------------- demodulazione
def magnitude8(iq, fs: float, remove_dc: bool = True) -> np.ndarray:
    """Inviluppo a 8 MS/s. Con remove_dc toglie la continua del ricevitore (mediana di I e di Q: robusta con impulsi radi)."""
    x = np.asarray(iq)
    if remove_dc:
        x = x - (np.median(x.real) + 1j * np.median(x.imag))
    m = np.abs(x).astype(np.float32)
    fr = Fraction(WORK_FS / fs).limit_denominator(200)
    if fr != 1:
        m = sg.resample_poly(m, fr.numerator, fr.denominator).astype(np.float32)
    return np.maximum(m, 0)


@dataclass
class Frame:
    t: float                  # istante dell'inizio del preambolo (s dall'inizio del buffer)
    value: int
    nbits: int
    corrected: int | None
    level: float
    icao: str = ""


def find_frames(iq, fs: float, accept_df=(17, 18, 11), known_icao=None, fix=True, remove_dc: bool = True) -> list[Frame]:
    """Trova i messaggi Mode S nel buffer. DF17/18: CRC=0 (o 1 bit corretto); DF11: CRC=0 (II=0)."""
    m = magnitude8(iq, fs, remove_dc)
    n = len(m) - 130
    if n <= 0:
        return []
    cs = np.concatenate([[0.0], np.cumsum(m, dtype=np.float64)])
    p = cs[4:] - cs[:-4]                                         # p[i] = somma di m[i:i+4]
    pu = sum(p[o:o + n] for o in _PRE) / 4.0
    g = sum(p[o:o + n] for o in _GAP) / len(_GAP)
    noise = 1.3 * float(np.percentile(p[:n], 25))                # fondo: percentile basso (i messaggi occupano poco)
    ok = (pu > 2.0 * g) & (pu > 2.5 * noise)
    score = pu - g
    cand = np.flatnonzero(ok)
    if len(cand) == 0:
        return []
    out: list[Frame] = []
    busy_until = -1
    for i in cand:
        if i < busy_until:
            continue
        # massimo locale del punteggio entro +-3 campioni
        lo, hi = max(i - 3, 0), min(i + 4, n)
        j = lo + int(np.argmax(score[lo:hi]))
        if j < i:
            continue
        best = None
        for d in (0, -1, 1, -2, 2):
            s = j + d
            if s < 0 or s + 64 + 8 * 112 + 4 > len(p):
                continue
            pos = s + 64 + 8 * np.arange(112)
            a, b = p[pos], p[pos + 4]
            bitsv = (a > b).astype(np.uint8)
            v = int("".join("1" if x else "0" for x in bitsv), 2)
            df = v >> 107
            if df in (17, 18):
                if fix:
                    v2, fb = fix_single_bit(v)
                else:
                    v2, fb = (v, None) if crc24(v, 112) == 0 else (None, None)
                if v2 is not None:
                    best = (s, v2, 112, fb, float(np.mean(np.maximum(a, b))))
                    break
            elif df == 11:
                v56 = v >> 56
                if crc24(v56, 56) == 0:
                    best = (s, v56, 56, None, float(np.mean(np.maximum(a[:56], b[:56]))))
                    break
        if best is None:
            continue
        s, v, nb, fb, lev = best
        df = v >> (nb - 5)
        if df not in accept_df:
            continue
        fr = Frame(s / WORK_FS, v, nb, fb, lev / 4.0, "%06X" % _bits(v, nb, 8, 32))
        out.append(fr)
        busy_until = s + 64 + 8 * nb
    return out


# ---------------------------------------------------------------- tracker
@dataclass
class Aircraft:
    icao: str
    callsign: str = ""
    alt_ft: int | None = None
    lat: float | None = None
    lon: float | None = None
    speed_kt: float | None = None
    heading: float | None = None
    vrate_fpm: int | None = None
    msgs: int = 0
    last: float = 0.0
    level: float = 0.0
    _even: tuple | None = None
    _odd: tuple | None = None


class Tracker:
    """Tiene l'elenco degli aerei: chiavi ICAO, posizione globale da coppie pari/dispari entro 10 s o locale da un
    riferimento (la posizione del ricevitore o l'ultima nota)."""

    def __init__(self, ref=None, timeout=60.0):
        self.ref = ref
        self.timeout = timeout
        self.ac: dict[str, Aircraft] = {}

    def update(self, fr: Frame, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        d = decode_frame(fr.value, fr.nbits)
        icao = d.get("icao")
        if not icao:
            return d
        a = self.ac.setdefault(icao, Aircraft(icao))
        a.msgs += 1
        a.last = now
        a.level = fr.level
        k = d.get("kind")
        if k == "ident":
            a.callsign = d["callsign"]
        elif k == "vel":
            for f, key in (("speed_kt", "speed_kt"), ("heading", "heading"), ("vrate_fpm", "vrate_fpm")):
                if key in d:
                    setattr(a, f, d[key])
        elif k == "pos":
            if "alt_ft" in d:
                a.alt_ft = d["alt_ft"]
            rec = (d["lat_cpr"], d["lon_cpr"], now)
            if d["odd"]:
                a._odd = rec
            else:
                a._even = rec
            pos = None
            if a._even and a._odd and abs(a._even[2] - a._odd[2]) <= 10.0:
                pos = cpr_global(a._even[0], a._even[1], a._odd[0], a._odd[1], last_even=a._even[2] > a._odd[2])
            if pos is None:
                ref = (a.lat, a.lon) if a.lat is not None else self.ref
                if ref is not None:
                    pos = cpr_local(d["lat_cpr"], d["lon_cpr"], d["odd"], ref[0], ref[1])
            if pos is not None:
                a.lat, a.lon = pos
        return d

    def purge(self, now: float | None = None):
        now = time.time() if now is None else now
        for k in [k for k, a in self.ac.items() if now - a.last > self.timeout]:
            del self.ac[k]

    def table(self) -> list[Aircraft]:
        return sorted(self.ac.values(), key=lambda a: -a.last)


# ---------------------------------------------------------------- generatore per le prove
def modulate(frames, fs: float, amp=1.0, spacing_us=200.0, lead_us=100.0, rng=None, noise_db=None, cfo_hz=0.0) -> np.ndarray:
    """Costruisce un buffer IQ con i messaggi dati (lista di (valore, nbits)) a fs, ampiezza 'amp' (anche lista),
    fase e frequenza casuali, rumore a 'noise_db' dB sotto 'amp' nella banda di campionamento."""
    rng = rng or np.random.default_rng()
    sp, lead = int(spacing_us * 8), int(lead_us * 8)
    amps = amp if isinstance(amp, (list, tuple)) else [amp] * len(frames)
    total = lead + sum(64 + 8 * nb + sp for _, nb in frames) + 800
    env = np.zeros(total, np.float32)
    pos = lead
    for (v, nb), a in zip(frames, amps):
        for o in _PRE:
            env[pos + o:pos + o + 4] = a
        for k in range(nb):
            bit = (v >> (nb - 1 - k)) & 1
            s = pos + 64 + 8 * k + (0 if bit else 4)
            env[s:s + 4] = a
        pos += 64 + 8 * nb + sp
    fr = Fraction(fs / WORK_FS).limit_denominator(200)
    if fr != 1:
        env = sg.resample_poly(env, fr.numerator, fr.denominator).astype(np.float32)
    n = np.arange(len(env))
    x = env * np.exp(1j * (rng.uniform(0, 6.28) + 2 * np.pi * cfo_hz * n / fs))
    if noise_db is not None:
        sig = float(np.max(amps))
        pn = sig ** 2 / 10 ** (noise_db / 10)
        x = x + math.sqrt(pn / 2) * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))
    return x.astype(np.complex64)
