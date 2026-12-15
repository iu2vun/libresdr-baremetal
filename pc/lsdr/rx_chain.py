"""Catena di ricezione decimata del PL 0.5, senza grafica: piani (R, semibanda, frequenza di uscita, scostamento del
quarzo del LO), scrittura dei registri CIC/CTRL, FIR e APPLY, e sorgenti I/Q per il ricevitore (scheda e simulata).
Lo streaming prende l'uscita finale (sorgente 6) a fs_out = fs_adc / R / (2 con la semibanda)."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

import fir_design as FD

FS_ADC = 30.72e6
DSP = 0x2000
R_CTRL, R_APPLY, R_STATUS = DSP + 0x00C, DSP + 0x010, DSP + 0x014
R_RM1, R_SH, R_C = DSP + 0x028, DSP + 0x02C, DSP + 0x030
NST = 5
R_MAX = 4096


def cic_cfg(R: int, g: int = 0) -> tuple[int, int, int]:
    """(R-1, scorrimento, costante) come nelle prove del PL: guadagno del CIC R^5 riportato a 1."""
    Gt = R ** NST
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    return R - 1, ceil_l - g, min(((1 << (ceil_l + 17)) + Gt // 2) // Gt, (1 << 18) - 1)


@dataclass(frozen=True)
class Plan:
    kind: str
    R: int
    hb: bool
    fs_adc: float = FS_ADC
    offset_hz: float = 0.0          # il segnale sta a +offset dal centro del flusso: LO = f_segnale - offset
    fpass_rel: float = 0.18         # banda passante e di stop del FIR rispetto a fs_fir = fs_adc / R
    fstop_rel: float = 0.30

    @property
    def fs_fir(self) -> float:
        return self.fs_adc / self.R

    @property
    def fs_out(self) -> float:
        return self.fs_fir / (2 if self.hb else 1)

    @property
    def usable_hz(self) -> float:
        """Semilarghezza utile attorno al centro del flusso (fino al bordo della banda passante del FIR)."""
        return self.fpass_rel * self.fs_fir

    def describe(self) -> str:
        return "%s: R=%d%s  fs_out=%.0f S/s  scostamento %+.0f Hz  banda utile +-%.0f Hz" % (
            self.kind, self.R, " +HB" if self.hb else "", self.fs_out, self.offset_hz, self.usable_hz)


# modo/uso -> (fs_out di riferimento, scostamento)
_KINDS = {"audio": (240e3, 60e3), "wfm": (960e3, 250e3), "ook433": (960e3, 250e3), "adsb": (3.84e6, 0.0),
          "digital": (480e3, 100e3), "wide": (7.68e6, 0.0), "raw": (FS_ADC, 0.0), "scan24": (15.36e6, 0.0), "scan24h": (7.68e6, 0.0)}
MODE_KIND = {"am": "audio", "nfm": "audio", "usb": "audio", "lsb": "audio", "cw": "audio", "wfm": "wfm"}


def make_plan(kind: str, fs_adc: float = FS_ADC, fs_out: float | None = None, offset_hz: float | None = None) -> Plan:
    """Piano per un uso ('audio', 'wfm', 'ook433', 'adsb', 'digital', 'wide', 'raw'); fs_out e offset sovrascrivono i valori
    di riferimento. R dev'essere intero: fs_out viene arrotondata al divisore esatto piu' vicino."""
    if kind not in _KINDS:
        raise ValueError("uso sconosciuto: %s" % kind)
    f0, off0 = _KINDS[kind]
    f = fs_out or f0
    off = off0 if offset_hz is None else offset_hz
    if kind == "raw":
        return Plan(kind, 1, False, fs_adc, off)
    if kind == "scan24":
        # scanner a salti: 15,36 MS/s senza semibanda, banda piatta +-5,5 MHz (FIR firls con compensazione del CIC)
        return Plan(kind, 2, False, fs_adc, 0.0, 0.36, 0.48)
    if kind == "scan24h":                     # come scan24 ma a meta' velocita' (7,68 MS/s, +-2,7 MHz): per PC lenti
        return Plan(kind, 4, False, fs_adc, 0.0, 0.36, 0.48)
    hb = True
    R = int(round(fs_adc / (f * 2)))
    if R < 1:
        hb, R = False, max(1, int(round(fs_adc / f)))
    if R > R_MAX:
        raise ValueError("fs_out troppo bassa: R=%d supera %d" % (R, R_MAX))
    return Plan(kind, R, hb, fs_adc, off)


def design_fir(plan: Plan, method: str | None = None, att_db: float = 80.0) -> np.ndarray:
    method = method or ("firls" if plan.kind.startswith("scan24") else "remez")
    fs = plan.fs_fir
    hu, _ = FD.design(plan.fs_adc, plan.R, plan.fpass_rel * fs, plan.fstop_rel * fs, method, att_db, 0.1, True)
    return FD.quantize(hu, 0.0)


def apply_plan(sdr, plan: Plan, hq: np.ndarray | None = None, timeout: float = 2.0) -> dict:
    """Scrive CIC, CTRL (abilitazione + semibanda), coefficienti del FIR (verificati) e dà APPLY. Ritorna lo STATUS."""
    hq = design_fir(plan) if hq is None else hq
    rm1, sh, c = cic_cfg(plan.R)
    sdr.wr(R_RM1, rm1)
    sdr.wr(R_SH, sh & 0xFF)
    sdr.wr(R_C, c)
    ctrl = sdr.rd(R_CTRL)
    sdr.wr(R_CTRL, (ctrl & ~3) | 1 | (2 if plan.hb else 0))
    st = FD.apply_to_board(sdr, hq, True, timeout)
    return st


def check_status(st: dict) -> list[str]:
    out = []
    if not st.get("in_funzione"):
        out.append("catena non in funzione")
    for k, n in (("sat_cic", "CIC"), ("sat_fir", "FIR"), ("sat_semibanda", "SEMIBANDA")):
        if st.get(k):
            out.append("saturazione " + n)
    return out


def suggest_shift(iq, shift: int, target_peak: float = 1400.0, lo: int = 0, hi: int = 18) -> int:
    """Scorrimento del flusso che porta il picco vicino a target_peak (su 2047): ogni unita' vale 6 dB."""
    peak = float(max(np.max(np.abs(iq.real)), np.max(np.abs(iq.imag)), 1.0))
    s = shift + int(round(math.log2(peak / target_peak)))
    return max(lo, min(hi, s))


# ---------------------------------------------------------------- sorgenti
def _board_cls():
    import sa_core as S
    import lsdr_net

    class BoardRxSource(S.BoardSource):
        """LibreSDR con la catena decimata: lo streaming parte dall'uscita finale (sorgente 6) con il piano scelto."""

        def __init__(self, sdr, rx, log=None):
            super().__init__(sdr, rx, log)
            self.src_id = lsdr_net.SRC_OUT
            self.shift = 11
            self.plan: Plan | None = None
            self.hq = None

        def _stream(self, on: bool):
            if on:
                self.rx.restart()
                self._c(self.sdr.stream_start, self.rx.port, self.src_id, lsdr_net.IQ_12, self.shift, 10, True, 0)
                self.flush(0.0)
            else:
                super()._stream(False)

        def configure(self, plan: Plan, hq=None) -> dict:
            """Cambia piano di decimazione: ferma il flusso, riscrive la catena, lo riavvia. Ritorna lo STATUS."""
            was = self._run
            self._stream(False)
            st = self._c(apply_plan, self.sdr, plan, hq)
            self.plan, self.fs = plan, plan.fs_out
            for m in check_status(st):
                self.log("ATTENZIONE: " + m)
            if was:
                self._stream(True)
            return st

        def retune(self, hz: float, settle: float = 0.04):
            """Sposta solo il LO e scarta i campioni del transitorio (scanner a salti)."""
            self._c(self.sdr.set_rx_lo, int(hz))
            self.flush(settle)

        def set_shift(self, shift: int):
            self.shift = int(shift)
            if self._run:
                self._stream(False)
                self._stream(True)

    return BoardRxSource


def connect_board(ip: str = "192.168.50.2", rate: float = FS_ADC, log=None):
    """Sorgente reale con la catena decimata; chiamare configure(piano) e poi start()."""
    return _board_cls().connect(ip, rate, log)


class SimRxSource:
    """Flusso decimato simulato: un 'mondo' di segnali a frequenze RF assolute, visti dal LO corrente."""

    def __init__(self, world=None, fs: float = 240e3, noise_dbfs: float = -70.0, seed: int = 1, lo_hz: float = 100e6):
        self.world = list(world or [])          # (f_rf, kind, params) oppure (f_rf, 'custom', funzione(n, fs, t0, lo))
        self.fs = fs
        self.noise = noise_dbfs
        self.rng = np.random.default_rng(seed)
        self.lo = lo_hz
        self.t = 0
        self.plan: Plan | None = None
        self._ph: dict[int, float] = {}
        self.configs: list[Plan] = []
        self.shift = 11

    def configure(self, plan: Plan, hq=None) -> dict:
        self.plan, self.fs = plan, plan.fs_out
        self.t = 0
        self.configs.append(plan)
        return {"in_funzione": True}

    def set_center(self, hz: float):
        self.lo = float(hz)

    def retune(self, hz: float, settle: float = 0.0):
        self.lo = float(hz)

    def set_gain(self, agc, db):
        pass

    def set_shift(self, s):
        self.shift = s

    def start(self):
        pass

    def close(self):
        pass

    def flush(self, settle=0.0):
        pass

    def status(self):
        return {"fs": self.fs, "lost_dgrams": 0}

    def get_samples(self, n: int, timeout: float = 2.0, fresh: bool = False):
        fs = self.fs
        t = (self.t + np.arange(n)) / fs
        x = (10 ** (self.noise / 20) / math.sqrt(2)) * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n))
        for k, (f_rf, kind, p) in enumerate(self.world):
            off = f_rf - self.lo
            if abs(off) > 0.48 * fs and kind != "custom":
                continue
            if kind == "custom":
                x = x + p(n, fs, self.t, self.lo)
                continue
            amp = p.get("amp", 0.1)
            ph0 = self._ph.get(k, 0.0)
            if kind == "am":
                env = amp * (1 + p.get("depth", 0.5) * np.sin(2 * np.pi * p.get("tone", 1000.0) * t))
                s = env * np.exp(2j * np.pi * off * t)
            elif kind in ("nfm", "wfm"):
                ph = 2 * np.pi * np.cumsum(p.get("dev", 3000.0 if kind == "nfm" else 50e3) * np.sin(2 * np.pi * p.get("tone", 1000.0) * t)) / fs
                if not hasattr(self, "_cum"):
                    self._cum = {}
                ph = ph + self._cum.get(k, 0.0)
                self._cum[k] = float(ph[-1])
                s = amp * np.exp(1j * ph) * np.exp(2j * np.pi * off * t)
            elif kind == "tone":
                s = amp * np.exp(2j * np.pi * off * t)
            else:
                continue
            x = x + s
        self.t += n
        return x.astype(np.complex64)
