"""Motore di ricezione senza grafica: sceglie il piano della catena, sintonizza LO e canale, legge i campioni dalla
sorgente (scheda o simulata) e li passa al demodulatore giusto.

  analogico  (am, nfm, wfm, usb, lsb, cw)  -> audio a 48 kHz, S-meter, squelch      (demod_core)
  adsb                                       -> messaggi Mode S e tabella aerei      (adsb_core)
  ook433                                     -> pacchetti di impulsi e protocolli    (rf433_core)
  digitale (catture a burst)                 -> capture() restituisce l'IQ da dare a digital_core"""
from __future__ import annotations

import time

import numpy as np
from scipy import signal

import adsb_core as AD
import demod_core as DC
import digital_core as DG
import rds_core as RDS
import rf433_core as RF
import rx_chain as RC

ANALOG = DC.MODES
USES = ANALOG + ("adsb", "ook433", "digital")


class RxEngine:
    def __init__(self, src, log=None):
        self.src = src
        self.log = log or (lambda *a: None)
        self.plan: RC.Plan | None = None
        self.mode = "am"
        self.f_hz = 0.0
        self.fine_hz = 0.0
        self.dem: DC.Demodulator | None = None
        self.cfg = DC.DemodConfig("am")
        self.tracker = AD.Tracker()
        self.pulse_buf = np.zeros(0, np.complex64)
        self._lp = None
        self.rds: RDS.RdsDecoder | None = None
        self.last_info: dict = {}
        self.last_iq = None

    # ---- sintonia ----
    def plan_for(self, mode: str, fs_out: float | None = None, offset_hz: float | None = None) -> RC.Plan:
        kind = RC.MODE_KIND.get(mode, mode)
        return RC.make_plan(kind, fs_out=fs_out, offset_hz=offset_hz)

    def tune(self, f_hz: float, mode: str, bw_hz: float | None = None, fs_out: float | None = None, **cfg):
        """Imposta modo e frequenza: se il piano cambia riconfigura la catena, poi porta il LO a f - offset."""
        if mode not in USES:
            raise ValueError("modo sconosciuto: %s" % mode)
        plan = self.plan_for(mode, fs_out)
        if plan != self.plan:
            self.src.configure(plan)
            self.plan = plan
            self.log(plan.describe())
        self.mode, self.f_hz, self.fine_hz = mode, float(f_hz), 0.0
        self.src.set_center(f_hz - plan.offset_hz)
        if mode in ANALOG:
            self.cfg = DC.DemodConfig(mode, offset_hz=plan.offset_hz, **({"bw_hz": bw_hz} if bw_hz else {}), **cfg)
            self.dem = DC.Demodulator(plan.fs_out, self.cfg)
        else:
            self.dem = None
        self.pulse_buf = np.zeros(0, np.complex64)
        self._lp = None
        self.rds = None
        if mode == "wfm" and abs(plan.fs_out / 240e3 - round(plan.fs_out / 240e3)) < 1e-6:
            self.rds = RDS.RdsDecoder(plan.fs_out)

    def fine_tune(self, delta_hz: float):
        """Sposta il canale dentro la banda gia' acquisita (senza toccare il LO)."""
        self.fine_hz = float(delta_hz)
        if self.dem is None:
            return
        self.cfg.offset_hz = self.plan.offset_hz + delta_hz
        self.dem.set_config(self.cfg)

    def set_config(self, **kw):
        """Cambia bw, squelch, volume, AGC, de-enfasi... al volo."""
        for k, v in kw.items():
            setattr(self.cfg, k, v)
        if self.dem is not None:
            self.dem.set_config(self.cfg)

    # ---- lettura ----
    def read(self, seconds: float = 0.05, timeout: float = 2.0):
        n = max(1024, int(self.plan.fs_out * seconds))
        return self.src.get_samples(n, timeout=timeout, fresh=True)

    def step(self, seconds: float = 0.05) -> dict:
        """Un blocco: ritorna {'audio': float32 48 kHz, 's_dbfs', 'squelch_open'} per i modi analogici,
        {'frames': [...], 'aircraft': tabella} per adsb, {'packets': [...]} per ook433."""
        iq = self.read(seconds if self.mode in ANALOG else max(seconds, 0.25 if self.mode == "adsb" else 0.5))
        if iq is None:
            return {}
        self.last_iq = iq
        if self.mode in ANALOG:
            a, info = self.dem.process(iq * (1.0 / 2048.0))      # 0 dBFS = tono di ampiezza 2048
            info = dict(info)
            info["audio"] = a
            if self.rds is not None and self.mode == "wfm":
                try:
                    info["rds"] = RDS.snapshot(self.rds.process(iq, self.plan.offset_hz + self.fine_hz))
                except Exception:                                  # noqa: BLE001  (RDS e' accessorio: mai fermare l'audio)
                    self.rds = None
            self.last_info = info
            return info
        if self.mode == "adsb":
            fr = AD.find_frames(iq, self.plan.fs_out)
            now = time.time()
            for f in fr:
                self.tracker.update(f, now)
            self.tracker.purge(now)
            out = {"frames": fr, "aircraft": self.tracker.table(), "fs": self.plan.fs_out}
            self.last_info = out
            return out
        if self.mode == "ook433":
            k = np.arange(len(iq))
            bb = iq * np.exp(-2j * np.pi * (self.plan.offset_hz + self.fine_hz) * k / self.plan.fs_out)
            # filtro di canale a +-40 kHz (telecomandi: pochi kHz di banda): toglie i vicini prima dell'inviluppo
            if self._lp is None or self._lp[0] != self.plan.fs_out:
                self._lp = (self.plan.fs_out, signal.firwin(255, 40e3, fs=self.plan.fs_out).astype(np.float32))
            bb = signal.fftconvolve(bb, self._lp[1], "same").astype(np.complex64)
            buf = bb                    # niente sovrapposizione: i pacchetti non vengono contati due volte
            env = np.abs(buf[::8])
            if np.percentile(env, 99) < 3.0 * np.percentile(env, 20):
                # solo rumore (nessuna portante a impulsi, meno di ~10 dB di dinamica): la soglia a percentili
                # taglierebbe il rumore in "impulsi" e inventerebbe pacchetti
                out = {"packets": [], "repeats": {}, "pulses": []}
                self.last_info = out
                return out
            (pk, rep), pul = RF.analyze_iq(buf, self.plan.fs_out)
            out = {"packets": [p for p in pk if p.bits], "repeats": rep, "pulses": pul}
            self.last_info = out
            return out
        return {"iq": iq}

    def capture(self, seconds: float):
        """Cattura contigua per i demodulatori digitali (digital_core): ritorna (iq centrato sul canale, fs)."""
        n = int(self.plan.fs_out * seconds)
        iq = self.src.get_samples(n, timeout=seconds + 3.0, fresh=True)
        if iq is None:
            return None, self.plan.fs_out
        k = np.arange(len(iq))
        iq = iq * np.exp(-2j * np.pi * (self.plan.offset_hz + self.fine_hz) * k / self.plan.fs_out)
        return iq.astype(np.complex64), self.plan.fs_out
