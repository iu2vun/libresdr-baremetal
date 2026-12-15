"""Decodifica RDS (Radio Data System, EN 50067) dall'FM in banda base, senza grafica.

Catena: IQ del canale (gia' sul flusso decimato, ad es. 960 kS/s) -> mixer sul canale e filtro +-100 kHz ->
decimazione a 240 kS/s -> discriminatore FM (segnale composito MPX) -> mixer a 57 kHz -> passa-basso ->
19 kS/s (16 campioni per bit) -> anello di Costas (BPSK) -> integra-e-scarica sui mezzi bit (codice bifase) ->
decodifica differenziale -> sincronismo di blocco con le sindromi (parole di offset A, B, C, C', D) -> gruppi.

Gruppi interpretati: 0A/0B (PS, TA, MS, AF), 2A/2B (RadioText), 4A (ora e data), PI, PTY, TP in ogni gruppo."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy import signal

RDS_BITRATE = 1187.5
FS_BASE = 19000.0                    # 16 campioni per bit
FS_MPX = 240000.0
SPB = 16
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "Cp": 0x350, "D": 0x1B4}
SYND = {v: k for k, v in OFFSETS.items()}
POLY = 0x5B9                         # x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1
NEXT = {"A": ("B",), "B": ("C", "Cp"), "C": ("D",), "Cp": ("D",), "D": ("A",)}

PTY_EU = ("NESSUNO", "NOTIZIE", "ATTUALITA", "INFORMAZIONI", "SPORT", "EDUCAZIONE", "DRAMMI", "CULTURA", "SCIENZA",
          "VARIETA", "POP", "ROCK", "MUSICA LEGGERA", "CLASSICA LEGG.", "CLASSICA", "ALTRA MUSICA", "METEO", "ECONOMIA",
          "BAMBINI", "SOCIALE", "RELIGIONE", "PHONE IN", "VIAGGI", "TEMPO LIBERO", "JAZZ", "COUNTRY", "NAZIONALE",
          "OLDIES", "FOLK", "DOCUMENTARI", "TEST ALLARME", "ALLARME")


def syndrome(word26: int) -> int:
    """Resto della divisione del blocco di 26 bit per il polinomio generatore (CRC a 10 bit senza inizializzazione)."""
    reg = word26
    for i in range(25, 9, -1):
        if reg & (1 << i):
            reg ^= POLY << (i - 10)
    return reg & 0x3FF


def _rds_char(c: int) -> str:
    return chr(c) if 0x20 <= c < 0x7F else (" " if c < 0x20 else "?" if c >= 0x80 else " ")


def block_check(data16: int, offset: int) -> int:
    """Parola di controllo a 10 bit di un blocco: CRC dei 16 bit con l'offset sommato (per il generatore di prova)."""
    reg = data16 << 10
    for i in range(25, 9, -1):
        if reg & (1 << i):
            reg ^= POLY << (i - 10)
    return (reg & 0x3FF) ^ offset


@dataclass
class RdsState:
    sync: bool = False
    pi: int | None = None
    ps: list = field(default_factory=lambda: [" "] * 8)
    ps_seen: int = 0
    rt: list = field(default_factory=lambda: [" "] * 64)
    rt_ab: int | None = None
    pty: int | None = None
    tp: bool = False
    ta: bool = False
    ms_music: bool = True
    af: list = field(default_factory=list)
    clock: str = ""
    groups: int = 0
    blocks_ok: int = 0
    blocks_bad: int = 0
    recent: list = field(default_factory=list)      # ultimi blocchi: 1 buono, 0 errato

    @property
    def ps_text(self) -> str:
        return "".join(self.ps)

    @property
    def rt_text(self) -> str:
        t = "".join(self.rt)
        i = t.find("\r")
        return (t[:i] if i >= 0 else t).rstrip()

    @property
    def pty_name(self) -> str:
        return PTY_EU[self.pty] if self.pty is not None and 0 <= self.pty < 32 else ""

    @property
    def block_ok_pct(self) -> float:
        r = self.recent[-100:]
        return 100.0 * sum(r) / len(r) if r else 0.0


class GroupParser:
    def __init__(self, st: RdsState):
        self.st = st

    def feed(self, blocks: dict):
        st = self.st
        a, b = blocks.get("A"), blocks.get("B")
        if a is not None:
            st.pi = a
        if b is None:
            return
        st.groups += 1
        gtype = (b >> 12) & 0xF
        ver_b = bool(b & 0x0800)
        st.tp = bool(b & 0x0400)
        st.pty = (b >> 5) & 0x1F
        c = blocks.get("C") if "C" in blocks else blocks.get("Cp")
        d = blocks.get("D")
        if gtype == 0:
            seg = b & 3
            st.ta = bool(b & 0x10)
            st.ms_music = bool(b & 0x08)
            if d is not None:
                st.ps[2 * seg] = _rds_char(d >> 8)
                st.ps[2 * seg + 1] = _rds_char(d & 0xFF)
                st.ps_seen |= 1 << seg
            if not ver_b and c is not None:
                for v in ((c >> 8) & 0xFF, c & 0xFF):
                    if 1 <= v <= 204:
                        f = 87.5 + 0.1 * v
                        if f not in st.af and len(st.af) < 25:
                            st.af.append(round(f, 1))
        elif gtype == 2:
            seg = b & 0xF
            ab = (b >> 4) & 1
            if st.rt_ab is not None and ab != st.rt_ab:
                st.rt = [" "] * 64
            st.rt_ab = ab
            if not ver_b:
                if c is not None:
                    st.rt[4 * seg] = _rds_char(c >> 8) if (c >> 8) != 0x0D else "\r"
                    st.rt[4 * seg + 1] = _rds_char(c & 0xFF) if (c & 0xFF) != 0x0D else "\r"
                if d is not None:
                    st.rt[4 * seg + 2] = _rds_char(d >> 8) if (d >> 8) != 0x0D else "\r"
                    st.rt[4 * seg + 3] = _rds_char(d & 0xFF) if (d & 0xFF) != 0x0D else "\r"
            elif d is not None and seg < 16:
                st.rt[2 * seg] = _rds_char(d >> 8) if (d >> 8) != 0x0D else "\r"
                st.rt[2 * seg + 1] = _rds_char(d & 0xFF) if (d & 0xFF) != 0x0D else "\r"
        elif gtype == 4 and not ver_b and c is not None and d is not None:
            mjd = ((b & 3) << 15) | (c >> 1)
            hh = ((c & 1) << 4) | (d >> 12)
            mm = (d >> 6) & 0x3F
            off = (d & 0x1F) * (-1 if d & 0x20 else 1) * 0.5
            if 0 <= hh < 24 and 0 <= mm < 60 and mjd > 40000:
                yp = int((mjd - 15078.2) / 365.25)
                mp = int((mjd - 14956.1 - int(yp * 365.25)) / 30.6001)
                day = mjd - 14956 - int(yp * 365.25) - int(mp * 30.6001)
                k = 1 if mp in (14, 15) else 0
                st.clock = "%02d/%02d/%04d %02d:%02d UTC %+.1fH" % (day, mp - 1 - k * 12, 1900 + yp + k, hh, mm, off)


class BitSync:
    """Sincronismo di blocco: cerca due blocchi consecutivi validi nell'ordine giusto, poi li segue."""

    def __init__(self, st: RdsState, parser: GroupParser):
        self.st, self.parser = st, parser
        self.reg = 0
        self.nbits = 0
        self.bitpos = 0
        self.expect: str | None = None
        self.pending: tuple[int, str] | None = None
        self.countdown = 0
        self.bad_run = 0
        self.group: dict = {}

    def _block(self, kind: str, word: int, ok: bool):
        st = self.st
        st.recent.append(1 if ok else 0)
        del st.recent[:-200]
        if ok:
            st.blocks_ok += 1
            self.group[kind] = (word >> 10) & 0xFFFF
        else:
            st.blocks_bad += 1
        if kind == "D" or (not ok and kind == "D"):
            if "B" in self.group:
                self.parser.feed(self.group)
            self.group = {}
        if kind == "A" and not ok:
            self.group = {}

    def push(self, bit: int):
        self.reg = ((self.reg << 1) | bit) & 0x3FFFFFF
        self.nbits += 1
        st = self.st
        if not st.sync:
            if self.nbits < 26:
                return
            s = syndrome(self.reg)
            kind = SYND.get(s)
            if self.pending is not None:
                p_at, p_kind = self.pending
                if self.nbits - p_at == 26:
                    if kind is not None and kind in NEXT[p_kind]:
                        st.sync = True
                        self.bad_run = 0
                        self.expect = kind
                        self.group = {}
                        self.countdown = 26
                        self._block(p_kind, 0, False)       # il primo blocco non e' stato registrato: non conta
                        st.blocks_bad -= 1
                        st.recent.pop()
                        self._accept(kind, self.reg)
                        return
                    self.pending = None
                elif self.nbits - p_at > 26:
                    self.pending = None
            if kind is not None and self.pending is None:
                self.pending = (self.nbits, kind)
            return
        self.countdown -= 1
        if self.countdown > 0:
            return
        self.countdown = 26
        order = self.expect
        nxt = NEXT[order]
        s = syndrome(self.reg)
        kind = SYND.get(s)
        if kind in nxt:
            self.bad_run = 0
            self._accept(kind, self.reg)
        else:
            self.bad_run += 1
            exp_k = nxt[0]
            self.expect = exp_k
            self._block(exp_k, self.reg, False)
            if self.bad_run >= 12:
                st.sync = False
                self.pending = None
                self.group = {}

    def _accept(self, kind: str, word: int):
        self.expect = kind
        self._block(kind, word, True)


class RdsDecoder:
    def __init__(self, fs_in: float = 960e3):
        self.state = RdsState()
        self.parser = GroupParser(self.state)
        self.sync = BitSync(self.state, self.parser)
        self.fs_in = float(fs_in)
        self.D1 = int(round(self.fs_in / FS_MPX))
        if abs(self.D1 * FS_MPX - self.fs_in) > 1:
            raise ValueError("fs_in dev'essere multiplo di 240 kS/s (ricevuto %.0f)" % fs_in)
        self.h1 = signal.firwin(129, 100e3, fs=self.fs_in).astype(np.float64)
        self.z1 = np.zeros(len(self.h1) - 1, np.complex128)
        self.ph_in = 0.0
        self.last = 0j
        self.ph57 = 0.0
        self.h2 = signal.firwin(161, 4.0e3, fs=FS_MPX).astype(np.float64)
        self.z2 = np.zeros(len(self.h2) - 1, np.complex128)
        self.dec_phase = 0
        self.fpos = 0.0
        self.prev_bb = 0j
        self.theta = 0.0
        self.freq = 0.0
        self.amp = 1.0
        self.r = np.zeros(0)
        self.t0 = 0
        self.prev_bit = 0
        self.snr_db = 0.0
        self.mpx_rms = 0.0

    def reset_text(self):
        self.state = RdsState()
        self.parser.st = self.state
        self.sync.st = self.state

    # ---- DSP ----
    def process(self, iq: np.ndarray, offset_hz: float) -> RdsState:
        n = len(iq)
        t = (self.ph_in + 2 * np.pi * (-offset_hz) / self.fs_in * np.arange(n))
        self.ph_in = float((self.ph_in + 2 * np.pi * (-offset_hz) / self.fs_in * n) % (2 * np.pi))
        x = iq.astype(np.complex128) * np.exp(1j * t)
        y, self.z1 = signal.lfilter(self.h1, 1.0, x, zi=self.z1)
        # decimazione con fase continua
        y = y[(self.D1 - self.dec_phase) % self.D1:: self.D1]
        self.dec_phase = (self.dec_phase + n) % self.D1
        if len(y) < 4:
            return self.state
        yy = np.concatenate([[self.last], y])
        self.last = y[-1]
        mpx = np.angle(yy[1:] * np.conj(yy[:-1])) * (FS_MPX / (2 * np.pi))      # Hz di deviazione istantanea
        self.mpx_rms = float(np.sqrt(np.mean(mpx ** 2)))
        k = self.ph57 + 2 * np.pi * 57e3 / FS_MPX * np.arange(len(mpx))
        self.ph57 = float((self.ph57 + 2 * np.pi * 57e3 / FS_MPX * len(mpx)) % (2 * np.pi))
        m = mpx * np.exp(-1j * k)
        b, self.z2 = signal.lfilter(self.h2, 1.0, m, zi=self.z2)
        b = b[::8]                                               # 30 kS/s
        fs_b = FS_MPX / 8
        # ricampionamento lineare a 19 kS/s con posizione frazionaria continua
        step = fs_b / FS_BASE
        buf = np.concatenate([[self.prev_bb], b])
        self.prev_bb = b[-1]
        pos = np.arange(self.fpos, len(buf) - 1, step)
        i0 = pos.astype(int)
        fr = pos - i0
        s = buf[i0] * (1 - fr) + buf[i0 + 1] * fr
        self.fpos = float(pos[-1] + step - (len(buf) - 1)) if len(pos) else self.fpos - (len(buf) - 1)
        if len(s) == 0:
            return self.state
        out = self._costas(s)
        self._bits(out)
        return self.state

    def _costas(self, s: np.ndarray) -> np.ndarray:
        out = np.empty(len(s))
        th, fr, amp = self.theta, self.freq, self.amp
        a_, b_ = 0.015, 0.00004
        for i, v in enumerate(s):
            z = v * complex(math.cos(-th), math.sin(-th))
            amp += 0.002 * (abs(z) - amp)
            za = z / (amp + 1e-9)
            err = za.real * za.imag
            err = max(-1.0, min(1.0, err))
            fr += b_ * err
            th += fr + a_ * err
            out[i] = za.real
        self.theta, self.freq, self.amp = th % (2 * math.pi), fr, amp
        return out

    def _bits(self, r_new: np.ndarray):
        self.r = np.concatenate([self.r, r_new])
        r = self.r
        if len(r) < SPB * 40:
            return
        # fase di temporizzazione migliore sugli ultimi ~2500 campioni: energia della differenza tra mezzi bit
        seg = r[-min(len(r), 3200):]
        best, bestp = -1.0, 0
        for p in range(SPB):
            nb = (len(seg) - p) // SPB
            if nb < 10:
                continue
            w = seg[p:p + nb * SPB].reshape(nb, SPB)
            d = w[:, :8].sum(axis=1) - w[:, 8:].sum(axis=1)
            e = float(np.sum(np.abs(d)))
            if e > best:
                best, bestp = e, p
        abs_off = len(self.r) - len(seg)
        cur = (self.t0 - abs_off) % SPB
        dphase = (bestp - cur + SPB // 2) % SPB - SPB // 2
        if abs(dphase) >= 2:
            self.t0 = (self.t0 + int(np.sign(dphase))) % SPB
        nb = (len(r) - self.t0) // SPB
        if nb <= 0:
            return
        w = r[self.t0:self.t0 + nb * SPB].reshape(nb, SPB)
        d = w[:, :8].sum(axis=1) - w[:, 8:].sum(axis=1)
        bits = (d > 0).astype(np.uint8)
        for bt in bits:
            self.sync.push(int(bt ^ self.prev_bit))
            self.prev_bit = int(bt)
        used = self.t0 + nb * SPB
        keep = max(0, len(r) - used)
        self.r = r[used - 0:]
        self.t0 = 0
        if len(self.r) > 6400:
            self.r = self.r[-6400:]


def snapshot(st: RdsState) -> dict:
    """Copia dello stato in tipi semplici, per passarla tra thread."""
    return dict(sync=st.sync, pi=st.pi, ps=st.ps_text, ps_full=st.ps_seen == 0xF, rt=st.rt_text, pty=st.pty, pty_name=st.pty_name,
                tp=st.tp, ta=st.ta, music=st.ms_music, af=list(st.af), clock=st.clock, groups=st.groups,
                ok=st.block_ok_pct, blocks=st.blocks_ok)
