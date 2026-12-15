"""Ricevitore TornadoSDR (PL 0.6 / FW 0.19) - GUI Tornado HP 9845C.
La scheda manda il flusso I/Q decimato dalla catena CIC+FIR+semibanda; sintonia fine, demodulazione, audio e decodifica
sono sul PC (rx_core / demod_core / digital_core / adsb_core / rf433_core).

Uso:  py lsdr_rx.py [--ip 192.168.50.2] [--sim] [--freq 100e6] [--mode wfm]
Tasti: F1-F8 softkey, Esc menu principale, su/giu = frequenza di un passo, PagSu/PagGiu = passo, F11 schermo intero,
cifre = immissione della frequenza in MHz."""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget

import adsb_core as AD
import demod_core as DC
import digital_core as DG
import hp9845 as H
import tornado_brand as BR
import rx_chain as RC
import rx_core as RX
import sa_core as S
from hp9845 import Key

APP = "TornadoSDR_Ricevitore"
STEPS = (100.0, 500.0, 1e3, 5e3, 6.25e3, 9e3, 10e3, 12.5e3, 25e3, 100e3, 1e6)
MODES = ("am", "nfm", "wfm", "usb", "lsb", "cw", "adsb", "ook433")
MODE_NAME = {"am": "AM", "nfm": "NFM", "wfm": "WFM", "usb": "USB", "lsb": "LSB", "cw": "CW", "adsb": "ADS-B",
             "ook433": "433", "digital": "DIGITALE"}
DIG_MODS = ("bpsk", "qpsk", "8psk", "16qam", "64qam", "2fsk", "4fsk", "gmsk", "ook", "4ask")
LINEAR = ("bpsk", "qpsk", "8psk", "16qam", "64qam")
PRBS = (None, 7, 9, 15)
F_MIN, F_MAX = 70e6, 6e9
ROWS_WF = 160
NFFT = 1024


def rec_dir() -> Path:
    """Cartella delle registrazioni: Documenti\\TornadoSDR (scrivibile anche con il programma installato)."""
    d = Path.home() / "Documents" / "TornadoSDR"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cfg_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APP / "settings.json"


def load_cfg() -> dict:
    try:
        return json.loads(cfg_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cfg(d: dict) -> None:
    try:
        p = cfg_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception:
        pass


def fmt_f(f: float) -> str:
    return "%.6f MHZ" % (f / 1e6) if f < 1e9 else "%.6f GHZ" % (f / 1e9)


def fmt_hz(v: float) -> str:
    v = abs(v)
    return "%g KHZ" % (v / 1e3) if v >= 1e3 else "%g HZ" % v


def spectrum(iq: np.ndarray, nfft: int = NFFT, nseg: int = 48) -> np.ndarray | None:
    """Spettro mediato in dBFS per bin (0 dBFS = tono di ampiezza 2048), con lo zero al centro."""
    n = min(len(iq) // nfft, nseg)
    if n < 1:
        return None
    seg = np.asarray(iq[-n * nfft:], np.complex64).reshape(n, nfft)
    w = np.hanning(nfft).astype(np.float32)
    x = np.fft.fftshift(np.fft.fft(seg * w, axis=1), axes=1)
    p = np.mean(np.abs(x) ** 2, axis=0) / (float(w.sum()) ** 2 * 2048.0 ** 2)
    return 10 * np.log10(p + 1e-20)


def bits_hex(bits: np.ndarray, n: int = 96) -> str:
    b = np.asarray(bits[:n], np.uint8)
    b = np.concatenate([b, np.zeros((-len(b)) % 8, np.uint8)])
    return np.packbits(b).tobytes().hex().upper()


def _wf_lut() -> np.ndarray:
    """Cascata: solo colori puri, nero -> blu -> ciano -> verde -> giallo -> bianco."""
    cols = [(0, 0, 0), (16, 16, 255), (0, 255, 255), (0, 255, 0), (255, 255, 0), (255, 255, 255)]
    lut = np.zeros((256, 3), np.uint8)
    for i in range(256):
        lut[i] = cols[min(len(cols) - 1, i * len(cols) // 256)]
    return lut


# ------------------------------------------------------------------------------------ audio
class AudioOut:
    def __init__(self, log):
        self.ok = False
        self.muted = False
        self.buf = np.zeros(0, np.float32)
        self.lock = threading.Lock()
        try:
            import sounddevice as sd
            self.st = sd.OutputStream(samplerate=48000, channels=1, dtype="float32", callback=self._cb)
            self.st.start()
            self.ok = True
        except Exception as e:  # noqa: BLE001
            log("AUDIO NON DISPONIBILE (%s): INSTALLA CON  py -m pip install sounddevice" % str(e)[:60], "warn")

    def push(self, a: np.ndarray):
        if not self.ok or self.muted or len(a) == 0:
            return
        with self.lock:
            self.buf = np.concatenate([self.buf, a])
            if len(self.buf) > 48000:
                self.buf = self.buf[-24000:]                 # niente ritardo che cresce

    def _cb(self, out, frames, _t, _status):
        with self.lock:
            n = min(frames, len(self.buf))
            out[:n, 0] = self.buf[:n]
            out[n:, 0] = 0.0
            self.buf = self.buf[n:]

    def close(self):
        if self.ok:
            try:
                self.st.stop()
                self.st.close()
            except Exception:
                pass


# ------------------------------------------------------------------------------------ thread di ricezione
class Rx(QObject):
    spec = Signal(object)       # dict(db, fs, offset)
    audio = Signal(object)
    info = Signal(dict)
    msg = Signal(str, str)

    def __init__(self, eng: RX.RxEngine):
        super().__init__()
        self.eng = eng
        self._cmds: queue.Queue = queue.Queue()
        self._run = False
        self._th = None
        self.dig = dict(mod="qpsk", baud=9600.0, beta=0.35, prbs=None)
        self.iq_file = None
        self.iq_n = 0

    def call(self, fn):
        self._cmds.put(fn)

    def start(self):
        self._run = True
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def stop(self):
        self._run = False
        if self._th:
            self._th.join(3.0)
        self.stop_iq()

    # ---- registrazione IQ (cf32 + meta SigMF) ----
    def start_iq(self, path: str):
        e = self.eng
        self.iq_file = open(path + ".sigmf-data", "wb")
        self.iq_n = 0
        meta = {"global": {"core:datatype": "cf32_le", "core:sample_rate": e.plan.fs_out, "core:version": "1.0.0",
                           "core:description": "TornadoSDR RX decimato; canale a %+.0f Hz dal centro del flusso" % (e.plan.offset_hz + e.fine_hz)},
                "captures": [{"core:sample_start": 0, "core:frequency": e.f_hz - e.plan.offset_hz,
                              "core:datetime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}], "annotations": []}
        Path(path + ".sigmf-meta").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def stop_iq(self):
        if self.iq_file:
            self.iq_file.close()
            self.iq_file = None

    def _emit_spec(self, iq):
        db = spectrum(iq)
        if db is not None:
            self.spec.emit(dict(db=db, fs=self.eng.plan.fs_out, offset=self.eng.plan.offset_hz + self.eng.fine_hz))
        if self.iq_file is not None and iq is not None:
            np.asarray(iq, np.complex64).tofile(self.iq_file)
            self.iq_n += len(iq)

    def _loop(self):
        while self._run:
            try:
                while True:
                    self._cmds.get_nowait()()
            except queue.Empty:
                pass
            except Exception as e:  # noqa: BLE001
                self.msg.emit("ERRORE: %s" % e, "err")
            if self.eng.plan is None:
                time.sleep(0.05)
                continue
            try:
                m = self.eng.mode
                if m in RX.ANALOG:
                    r = self.eng.step(0.1)
                    if not r:
                        time.sleep(0.05)
                        continue
                    self.audio.emit(r["audio"])
                    self._emit_spec(self.eng.last_iq)
                    self.info.emit(dict(kind="analog", s=r["s_dbfs"], sq=r["squelch_open"], rds=r.get("rds")))
                elif m == "adsb":
                    r = self.eng.step(0.25)
                    if not r:
                        time.sleep(0.05)
                        continue
                    self._emit_spec(self.eng.last_iq)
                    self.info.emit(dict(kind="adsb", ac=r["aircraft"], nf=len(r["frames"])))
                elif m == "ook433":
                    r = self.eng.step(0.5)
                    if not r:
                        time.sleep(0.05)
                        continue
                    self._emit_spec(self.eng.last_iq)
                    self.info.emit(dict(kind="ook", packets=r["packets"], pulses=len(r["pulses"])))
                else:
                    self._digital()
            except Exception as e:  # noqa: BLE001
                self.msg.emit("ERRORE %s: %s" % (self.eng.mode, e), "err")
                time.sleep(0.3)

    def _digital(self):
        e = self.eng
        iq = e.read(0.5, timeout=3.0)
        if iq is None:
            time.sleep(0.05)
            return
        e.last_iq = iq
        self._emit_spec(iq)
        fs = e.plan.fs_out
        k = np.arange(len(iq))
        x = (iq * np.exp(-2j * np.pi * (e.plan.offset_hz + e.fine_hz) * k / fs) / 2048.0).astype(np.complex64)
        d = dict(self.dig)
        t0 = time.time()
        out = dict(kind="digital", mod=d["mod"], baud=d["baud"])
        try:
            if d["mod"] in LINEAR:
                r = DG.demod_linear(x, fs, d["baud"], d["mod"], beta=d["beta"], prbs_order=d["prbs"])
                out.update(lin=True, sym=r.symbols[-1500:], evm=r.evm_db, cfo=r.cfo_hz, ppm=r.timing_ppm, ber=r.ber,
                           nerr=r.nerr, nbits=r.nbits, sync=r.sync, bits=bits_hex(r.bits))
            elif d["mod"] in ("2fsk", "4fsk", "gmsk"):
                r = DG.demod_fsk(x, fs, d["baud"], levels=4 if d["mod"] == "4fsk" else 2, prbs_order=d["prbs"])
                out.update(lin=False, soft=r.soft[-600:], centers=r.centers, cfo=r.offset_hz, dev=r.dev_hz, ber=r.ber,
                           nerr=r.nerr, nbits=r.nbits, sync=r.sync, bits=bits_hex(r.bits))
            else:
                r = DG.demod_ook(x, fs, d["baud"], levels=4 if d["mod"] == "4ask" else 2, prbs_order=d["prbs"])
                out.update(lin=False, soft=r.soft[-600:], centers=r.centers, cfo=0.0, dev=0.0, ber=r.ber, nerr=r.nerr,
                           nbits=r.nbits, sync=r.sync, bits=bits_hex(r.bits))
        except Exception as ex:  # noqa: BLE001
            out.update(lin=False, error=str(ex)[:70], soft=np.zeros(0), centers=np.zeros(0), bits="")
        out["cpu"] = time.time() - t0
        self.info.emit(out)


# ------------------------------------------------------------------------------------ finestra
class Main(QWidget):
    def __init__(self, src, label: str, cfg: dict, sim: bool):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - RICEVITORE TORNADOSDR")
        self.src, self.label, self.cfg, self.sim = src, label, cfg, sim
        self.f = float(cfg.get("f", 100e6))
        self.mode = cfg.get("mode", "wfm") if cfg.get("mode") in MODES + ("digital",) else "wfm"
        self.bw = float(cfg.get("bw", 0.0))
        self.step = float(cfg.get("step", 12500.0))
        self.fine = 0.0
        self.volume = float(cfg.get("volume", 1.0))
        self.squelch = cfg.get("squelch", None)
        self.agc = bool(cfg.get("agc", True))
        self.rxgain = cfg.get("rxgain", None)        # None = AGC hardware dell'AD9363, numero = dB manuali
        self.deemph = float(cfg.get("deemph", 50.0))
        self.cw_tone = float(cfg.get("cw_tone", 700.0))
        self.ref = float(cfg.get("ref", -40.0))
        self.dig = dict(mod="qpsk", baud=9600.0, beta=0.35, prbs=None)
        self.dig.update({k: v for k, v in cfg.get("dig", {}).items() if k in self.dig})
        self.s_dbfs = -200.0
        self.sq_open = False
        self.packets: list = []
        self.rds = None
        self.wav = None
        self.rec_iq = False
        self._cb = None
        self._menu = "main"
        self._wf = np.full((ROWS_WF, NFFT), -140.0, np.float32)
        self._wf_key = None
        self._nspec = 0
        self._t_spec = time.time()
        self._fps = 0.0
        self.last_dig: dict = {}
        self.last_ac: list = []

        # --- widget ---
        self.header = H.TextLines(1)
        self.pw = pg.PlotWidget(background="#000000")
        self.pwf = pg.PlotWidget(background="#000000")
        self.right = QStackedWidget()
        self.v_analog = H.TextLines(18)
        self.v_dig = QWidget()
        self.v_adsb = H.TextLines(20)
        self.v_433 = H.TextLines(20)
        self.cons = pg.PlotWidget(background="#000000")
        self.dig_txt = H.TextLines(7)
        dl = QVBoxLayout(self.v_dig)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(self.cons, 1)
        dl.addWidget(self.dig_txt)
        for w in (self.v_analog, self.v_dig, self.v_adsb, self.v_433):
            self.right.addWidget(w)
        self.info = H.TextLines(2)
        self.console = H.ConsoleView(3)
        self.prompt = H.PromptLine()
        self.sep = H.Separator()
        self.keys = H.SoftKeyBar()
        self.status = H.TextLines(1)

        left = QVBoxLayout()
        left.setSpacing(2)
        left.addWidget(self.pw, 3)
        left.addWidget(self.pwf, 2)
        body = QHBoxLayout()
        body.setSpacing(6)
        body.addLayout(left, 5)
        body.addWidget(self.right, 4)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        lay.addWidget(self.header)
        lay.addLayout(body, 1)
        for w in (self.info, self.console, self.prompt, self.sep, self.keys, self.status):
            lay.addWidget(w)

        self._build_plots()
        self._build_menus()
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        self.prompt.step.connect(lambda d: self._nudge(d))
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("Esc"), self, activated=lambda: self._goto("main"))
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_full)
        QShortcut(QKeySequence("Up"), self, activated=lambda: self._nudge(+1))
        QShortcut(QKeySequence("Down"), self, activated=lambda: self._nudge(-1))
        QShortcut(QKeySequence("PgUp"), self, activated=lambda: self._cycle_step(+1))
        QShortcut(QKeySequence("PgDown"), self, activated=lambda: self._cycle_step(-1))

        crt = cfg.get("crt", {})
        self.crt = H.CrtOverlay(self, H.CrtSettings(**{k: v for k, v in crt.items() if k in H.CrtSettings.__dataclass_fields__}))

        self.audio = AudioOut(self.log)
        self.eng = RX.RxEngine(src, lambda *a: self.log(" ".join(str(x) for x in a), "info"))
        self.rx = Rx(self.eng)
        self.rx.dig.update(self.dig)
        self.rx.spec.connect(self._on_spec)
        self.rx.audio.connect(self._on_audio)
        self.rx.info.connect(self._on_info)
        self.rx.msg.connect(self.log)

        self._tick_header()
        QTimer(self, interval=1000, timeout=self._tick_header).start()
        self.prompt.set_hint("DIGITA LA FREQUENZA IN MHZ, OPPURE USA I SOFTKEY (F1-F8)")
        self._goto("main")
        self._show_view()
        self.log("TORNADOSDR RICEVITORE - %s" % label, "info")
        self.log("0 DBFS = TONO COMPLESSO CON I E Q DI AMPIEZZA 2048", "info")
        self.setFocus()

    # ---- avvio / arresto ----
    def start(self):
        try:
            if hasattr(self.src, "start"):
                self.src.start()
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE AVVIO SORGENTE: %s" % e, "err")
        self.rx.start()
        self._apply_rxgain()
        self._retune()

    def closeEvent(self, ev):  # noqa: N802
        self.rx.stop()
        if self.wav:
            self.wav.close()
        self.audio.close()
        try:
            self.src.close()
        except Exception:
            pass
        c = self.crt.cfg
        save_cfg(dict(f=self.f, mode=self.mode, bw=self.bw, step=self.step, volume=self.volume, squelch=self.squelch,
                      agc=self.agc, rxgain=self.rxgain, deemph=self.deemph, cw_tone=self.cw_tone, ref=self.ref, dig=self.dig,
                      crt=dict(enabled=c.enabled, blur=c.blur, glow=c.glow, scan=c.scan, corner=c.corner)))
        super().closeEvent(ev)

    def _apply_rxgain(self):
        try:
            self.src.set_gain(self.rxgain is None, int(self.rxgain or 0))
            self.log("GUADAGNO RX: " + ("AGC HARDWARE" if self.rxgain is None else "%d DB MANUALE" % self.rxgain))
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE GUADAGNO RX: %s" % e, "err")

    def log(self, text: str, kind: str = "info"):
        self.console.log(text, kind)

    # ---- grafici ----
    def _build_plots(self):
        pen_w = pg.mkPen("#FFFFFF")
        for pw in (self.pw, self.pwf, self.cons):
            pw.setMenuEnabled(False)
            pw.hideButtons()
            for ax in ("left", "bottom"):
                a = pw.getAxis(ax)
                a.setPen(pen_w)
                a.setTextPen(pen_w)
            pw.showGrid(x=True, y=True, alpha=0.35)
        self.pw.setLabel("bottom", "KHZ DAL CANALE")
        self.pw.setLabel("left", "DBFS")
        self.curve = self.pw.plot([], [], pen=pg.mkPen("#FFFF00", width=1))
        self.region = pg.LinearRegionItem([-6, 6], movable=False, brush=pg.mkBrush(16, 16, 255, 110),
                                          pen=pg.mkPen("#00FFFF"))
        self.pw.addItem(self.region)
        self.pw.getViewBox().setMouseEnabled(x=False, y=False)
        self.pw.getViewBox().scene().sigMouseClicked.connect(self._click)
        self.pwf.getViewBox().setMouseEnabled(x=False, y=False)
        self.pwf.invertY(True)
        self.pwf.setYRange(0, ROWS_WF, padding=0)
        self.pwf.setXLink(self.pw)
        self.pwf.getAxis("left").setStyle(showValues=False)
        self.img = pg.ImageItem(axisOrder="row-major")
        self.img.setLookupTable(_wf_lut())
        self.pwf.addItem(self.img)
        self.cons.setAspectLocked(False)
        self.scat = pg.ScatterPlotItem(size=3, pen=None, brush=pg.mkBrush("#00FFFF"))
        self.cons.addItem(self.scat)
        self._set_ylim()

    def _set_ylim(self):
        self.pw.setYRange(self.ref - 90, self.ref, padding=0)
        self.img.setLevels((self.ref - 80, self.ref))

    def _click(self, ev):
        vb = self.pw.getViewBox()
        if not self.pw.sceneBoundingRect().contains(ev.scenePos()):
            return
        x_khz = vb.mapSceneToView(ev.scenePos()).x()
        self.fine = self.fine + x_khz * 1e3
        self._apply_fine()

    def _chan_half_bw(self) -> float:
        if self.mode == "digital":
            return self.dig["baud"] * (1 + self.dig["beta"]) / 2.0
        if self.mode == "adsb":
            return 1.0e6
        if self.mode == "ook433":
            return 100e3
        return (self.bw if self.bw > 0 else DC.DEFAULT_BW.get(self.mode, 12500.0)) / 2.0

    def _update_region(self):
        h = self._chan_half_bw() / 1e3
        self.region.setRegion([-h, h])

    def _on_spec(self, d: dict):
        db, fs, off = d["db"], d["fs"], d["offset"]
        key = (round(fs), round(off))
        new_rect = None
        n = len(db)
        x0 = (-fs / 2 - off) / 1e3
        x1 = (fs / 2 - off) / 1e3
        if key != self._wf_key:
            self._wf_key = key
            self._wf[:] = -140.0
            self.pw.setXRange(x0, x1, padding=0)
            new_rect = QRectF(x0, 0, x1 - x0, ROWS_WF)
            self._update_region()
        x = np.linspace(x0, x1, n)
        self.curve.setData(x, db)
        self._wf = np.roll(self._wf, 1, axis=0)
        self._wf[0] = db
        self.img.setImage(self._wf, autoLevels=False, levels=(self.ref - 80, self.ref))
        if new_rect is not None:
            self.img.setRect(new_rect)          # dopo setImage: la scala dipende dalle dimensioni dell'immagine
        self._nspec += 1
        now = time.time()
        if now - self._t_spec > 1.0:
            self._fps = self._nspec / (now - self._t_spec)
            self._nspec, self._t_spec = 0, now

    def _on_audio(self, a):
        self.audio.push(a)
        if self.wav is not None and len(a):
            self.wav.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())

    def _on_info(self, d: dict):
        k = d["kind"]
        want = "analog" if self.mode in RX.ANALOG else {"digital": "digital", "adsb": "adsb", "ook433": "ook"}[self.mode]
        if k != want:
            return                                      # dato in ritardo di un modo appena lasciato
        if k == "analog":
            self.s_dbfs, self.sq_open = d["s"], d["sq"]
            self.rds = d.get("rds")
            self._draw_analog()
        elif k == "adsb":
            self.last_ac = d["ac"]
            self._draw_adsb()
        elif k == "ook":
            now = datetime.now(timezone.utc).strftime("%H:%M:%S")
            t = time.time()
            for p in d["packets"]:
                if len(p.bits) < 8 and not p.proto:
                    continue                                    # frammento di un pacchetto spezzato
                for e in self.packets[::-1][:6]:
                    if e[1].bits == p.bits and t - e[3] < 1.5:
                        e[2][0] += 1                           # stessa trama ripetuta: un'unica riga con il conteggio
                        e[3] = t
                        break
                else:
                    self.packets.append([now, p, [1], t])
            del self.packets[:-200]
            self._draw_433()
        elif k == "digital":
            self.last_dig = d
            self._draw_digital()

    # ---- pannelli di destra ----
    def _show_view(self):
        i = 0 if self.mode in RX.ANALOG else {"digital": 1, "adsb": 2, "ook433": 3}[self.mode]
        self.right.setCurrentIndex(i)
        self._update_region()
        self._wf_key = None

    def _draw_analog(self):
        v = self.v_analog
        s = self.s_dbfs
        n = int(max(0.0, min(1.0, (s + 100.0) / 100.0)) * 36)
        col = "green" if self.sq_open else "red"
        v.set_line(0, [("S-METER  ", "white"), ("%+6.1f DBFS" % s, "yellow")])
        v.set_line(1, [("[", "white"), ("#" * n, col), (" " * (36 - n), "white"), ("]", "white")])
        v.set_line(2, [("SQUELCH ", "white"), ("APERTO" if self.sq_open else "CHIUSO", col),
                       ("   SOGLIA %s" % ("OFF" if self.squelch is None else "%+.0f DBFS" % self.squelch), "cyan")])
        v.set_line(4, [("MODO   ", "white"), (MODE_NAME[self.mode], "yellow")])
        v.set_line(5, [("BANDA  ", "white"), (fmt_hz(self.bw if self.bw > 0 else DC.DEFAULT_BW.get(self.mode, 0.0)), "yellow")])
        v.set_line(6, [("VOLUME ", "white"), ("%d %%" % round(self.volume * 100), "yellow"),
                       ("   AUDIO %s" % ("MUTO" if self.audio.muted else "ON" if self.audio.ok else "ASSENTE"), "cyan")])
        v.set_line(3, [("GUAD RX", "white"), (" AGC HW" if self.rxgain is None else " %d DB" % self.rxgain, "yellow")])
        if self.mode in ("usb", "lsb", "cw", "am", "nfm"):
            v.set_line(7, [("AGC    ", "white"), ("ON" if self.agc else "OFF", "yellow")])
        if self.mode == "wfm":
            v.set_line(7, [("DEENF. ", "white"), ("%d US" % self.deemph, "yellow")])
        for i in range(9, 18):
            v.set_line(i, [])
        r = self.rds if self.mode == "wfm" else None
        if self.mode == "wfm":
            if not r or not r["sync"]:
                v.set_line(9, [("RDS    ", "white"), ("NESSUN SEGNALE" if not r or r["groups"] == 0 else "SINCRONISMO PERSO", "red")])
            else:
                v.set_line(9, [("RDS    ", "white"), ("SINCRONIZZATO", "green"), ("  BLOCCHI OK %3.0f %%" % r["ok"], "cyan")])
                v.set_line(10, [("PI     ", "white"), ("%04X" % (r["pi"] or 0), "yellow"),
                                ("   PTY ", "white"), ("%d %s" % (r["pty"] or 0, r["pty_name"]), "yellow")])
                v.set_line(11, [("NOME   ", "white"), (r["ps"] if r["ps"].strip() else "........", "green" if r["ps_full"] else "yellow")])
                flags = [t for t, on in (("TP", r["tp"]), ("TA", r["ta"]), ("MUSICA" if r["music"] else "PARLATO", True)) if on]
                v.set_line(12, [("FLAG   ", "white"), (" ".join(flags), "cyan")])
                rt = r["rt"]
                v.set_line(13, [("TESTO  ", "white"), (rt[:32], "yellow")])
                if len(rt) > 32:
                    v.set_line(14, [("       ", "white"), (rt[32:64], "yellow")])
                if r["clock"]:
                    v.set_line(15, [("ORA    ", "white"), (r["clock"], "cyan")])
                if r["af"]:
                    v.set_line(16, [("AF MHZ ", "white"), (" ".join("%.1f" % f for f in r["af"][:6]), "cyan")])

    def _draw_adsb(self):
        v = self.v_adsb
        v.set_line(0, [("ICAO   CALL     QUOTA VEL RTA   LAT      LON    MSG", "!white")])
        now = time.time()
        for i in range(1, 20):
            if i - 1 < len(self.last_ac):
                a = self.last_ac[i - 1]
                alt = "%5d" % a.alt_ft if a.alt_ft is not None else "    -"
                vel = "%3d" % a.speed_kt if a.speed_kt is not None else "  -"
                hdg = "%3d" % a.heading if a.heading is not None else "  -"
                pos = "%7.3f %8.3f" % (a.lat, a.lon) if a.lat is not None else "      -        -"
                age = now - a.last
                v.set_line(i, [("%-6s %-8s %s %s %s %s %4d" % (a.icao, a.callsign or "-", alt, vel, hdg, pos, a.msgs),
                                "green" if age < 10 else "cyan" if age < 30 else "white")])
            else:
                v.set_line(i, "")

    def _draw_433(self):
        v = self.v_433
        v.set_line(0, [("ORA      PROTOCOLLO  T(US)  N BIT", "!white")])
        rows = self.packets[-19:][::-1]
        for i in range(1, 20):
            if i - 1 < len(rows):
                t, p, n, _ = rows[i - 1]
                f = " ".join("%s=%s" % kv for kv in list(p.fields.items())[:3])
                v.set_line(i, [("%s %-9s %4.0f x%-2d " % (t, (p.proto or p.mod)[:9], p.T_us, n[0]), "yellow"), ("%s %s" % (p.bits[:24], f[:16]), "green")])
            else:
                v.set_line(i, "")

    def _draw_digital(self):
        d = self.last_dig
        t = self.dig_txt
        if not d:
            return
        if "error" in d:
            t.set_line(0, [("ERRORE %s" % d["error"], "red")])
            return
        if d.get("lin"):
            s = d["sym"]
            self.scat.setData(np.real(s), np.imag(s))
            self.cons.setRange(xRange=(-1.7, 1.7), yRange=(-1.7, 1.7), padding=0)
            t.set_line(0, [("EVM %6.1f DB   CFO %+8.1f HZ   CLOCK %+6.0f PPM" % (d["evm"], d["cfo"], d["ppm"]), "yellow")])
        else:
            y = np.asarray(d["soft"], float)
            self.scat.setData(np.arange(len(y)), y)
            if len(y):
                lo, hi = float(np.min(y)), float(np.max(y))
                self.cons.setRange(xRange=(0, max(len(y), 10)), yRange=(lo - 0.1 * (hi - lo + 1e-9), hi + 0.1 * (hi - lo + 1e-9)), padding=0)
            t.set_line(0, [("DEV %7.0f HZ   OFFSET %+8.1f HZ   LIVELLI %d" % (d["dev"], d["cfo"], len(d["centers"])), "yellow")])
        ber = "%.2e" % d["ber"] if d.get("ber") is not None else "-"
        t.set_line(1, [("MOD %s  %g BD  SYNC %s" % (d["mod"].upper(), d["baud"], "SI" if d.get("sync") else "NO"),
                        "green" if d.get("sync") else "white"),
                       ("   BER %s (%d/%d)" % (ber, d.get("nerr", 0), d.get("nbits", 0)), "cyan")])
        t.set_line(2, [("BIT %s" % d["bits"][:32], "white")])
        t.set_line(3, [("    %s" % d["bits"][32:64], "white")])
        t.set_line(4, [("ELABORAZIONE %.2f S PER 0,5 S DI SEGNALE" % d["cpu"], "cyan")])

    # ---- testata, informazioni, stato ----
    def _tick_header(self):
        t = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  RICEVITORE TORNADOSDR  ", "white"),
                                 ("PL 0.6 / FW 0.19   ", "cyan"), ("UTC %s" % t, "yellow")])
        self._info()
        self._status()

    def _info(self):
        p = self.eng.plan
        self.info.set_line(0, [("FREQ ", "white"), (fmt_f(self.f), "yellow"), ("  %s  " % MODE_NAME[self.mode], "green"),
                               ("FINE %+.0f HZ  PASSO %s" % (self.fine, fmt_hz(self.step)), "white")])
        plan = "R=%d%s  %.0f KS/S  LO %s" % (p.R, "+HB" if p.hb else "", p.fs_out / 1e3, fmt_f(self.f - p.offset_hz)) if p else "-"
        rec = ("  REC WAV" if self.wav else "") + ("  REC IQ" if self.rec_iq else "")
        self.info.set_line(1, [("RIF %+.0f DBFS  " % self.ref, "cyan"), ("PIANO %s" % plan, "cyan"), (rec, "red")])

    def _status(self):
        try:
            st = self.src.status()
        except Exception:
            st = {}
        if "lost_dgrams" in st:
            txt = "%s   %.1f MB/S   PERSI %d   SPETTRO %.0f/S" % (self.label, st.get("MB/s", 0), st["lost_dgrams"], self._fps)
        else:
            txt = "%s   SPETTRO %.0f/S" % (self.label, self._fps)
        self.status.set_line(0, [(txt, "white")])

    # ---- comandi ----
    def _retune(self):
        f, mode, bw = self.f, self.mode, self.bw
        kw = dict(squelch_db=self.squelch, volume=self.volume, agc=self.agc, deemph_us=self.deemph, cw_tone_hz=self.cw_tone)
        fine = self.fine

        def job():
            self.eng.tune(f, mode, bw if bw > 0 else None, **(kw if mode in RX.ANALOG else {}))
            self.eng.fine_tune(fine)

        self.rx.call(job)
        self._show_view()

    def _apply_fine(self):
        fine = self.fine
        self.rx.call(lambda: self.eng.fine_tune(fine))
        self._wf_key = None
        self._update_region()
        self.log("SINTONIA FINE %+.0f HZ" % fine, "info")

    def _cfg_live(self):
        kw = dict(squelch_db=self.squelch, volume=self.volume, agc=self.agc, deemph_us=self.deemph, cw_tone_hz=self.cw_tone,
                  bw_hz=self.bw)
        if self.mode in RX.ANALOG:
            self.rx.call(lambda: self.eng.set_config(**kw))
        self._update_region()

    def set_freq(self, f: float):
        if not self.sim and not F_MIN <= f <= F_MAX:
            raise ValueError("FUORI DALLA GAMMA DELL'AD9363 (70 MHZ - 6 GHZ)")
        self.f, self.fine = float(f), 0.0
        self._retune()

    def set_mode(self, m: str):
        self.mode, self.bw, self.fine = m, 0.0, 0.0
        if m == "adsb":
            self.f = 1090e6
        elif m == "ook433":
            self.f = 433.92e6
        self._retune()
        self.log("MODO %s" % MODE_NAME[m], "ok")

    def _nudge(self, d: int):
        try:
            self.set_freq(self.f + d * self.step)
        except ValueError as e:
            self.log(str(e), "err")

    def _cycle_step(self, d: int):
        i = STEPS.index(self.step) if self.step in STEPS else 6
        self.step = STEPS[(i + d) % len(STEPS)]

    def _rec_wav(self):
        if self.wav:
            return
        name = str(rec_dir() / ("rx_%s.wav" % datetime.now().strftime("%Y%m%d_%H%M%S")))
        w = wave.open(name, "wb")
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        self.wav = w
        self.log("REGISTRO AUDIO: DOCUMENTI\\TORNADOSDR\\%s" % os.path.basename(name), "ok")

    def _rec_iq(self):
        if self.rec_iq:
            return
        name = str(rec_dir() / ("rx_%s" % datetime.now().strftime("%Y%m%d_%H%M%S")))
        self.rx.call(lambda: self.rx.start_iq(name))
        self.rec_iq = True
        self.log("REGISTRO IQ: DOCUMENTI\\TORNADOSDR\\%s.sigmf-data (CF32)" % os.path.basename(name), "ok")

    def _rec_stop(self):
        if self.wav:
            self.wav.close()
            self.wav = None
        if self.rec_iq:
            self.rx.call(self.rx.stop_iq)
            self.rec_iq = False
        self.log("REGISTRAZIONE FERMA", "info")

    def _ask(self, label, initial, cb):
        self._cb = cb
        self.prompt.begin(label, initial)

    def _accepted(self, text: str):
        cb, self._cb = self._cb, None
        self.setFocus()
        if cb is None or not text.strip():
            return
        try:
            cb(text)
        except ValueError as e:
            self.log("VALORE NON VALIDO: %s" % e, "err")

    def _cancelled(self):
        self._cb = None
        self.setFocus()

    def keyPressEvent(self, e):  # noqa: N802
        t = e.text()
        if t and t in "0123456789.," and not self.prompt.active:
            self._ask("FREQ MHZ", t, lambda s: self.set_freq(S.parse_freq(s, 1e6)))
        else:
            super().keyPressEvent(e)

    # ---- menu softkey ----
    def _key(self, i: int):
        if self.prompt.active:
            self.prompt.end()
            self._cb = None
        self.keys.trigger(i)
        self._info()

    def _goto(self, name: str):
        self._menu = name
        self.keys.set_keys(self.menus[name])

    def _toggle_full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _set_dig(self, **kw):
        self.dig.update(kw)
        self.rx.dig.update(kw)
        self._update_region()
        self.log("DIGITALE: %s %g BD ROLLOFF %.2f PRBS %s" % (self.dig["mod"].upper(), self.dig["baud"], self.dig["beta"],
                                                                "OFF" if self.dig["prbs"] is None else "PRBS%d" % self.dig["prbs"]), "info")

    def _build_menus(self):
        go = lambda n: (lambda: self._goto(n))  # noqa: E731
        back = Key("INDIETRO", go("main"))

        def mode_key(m):
            return Key(MODE_NAME[m], lambda: self.set_mode(m), lambda: self.mode == m)

        def cyc(seq, cur):
            return seq[(seq.index(cur) + 1) % len(seq)]

        def ask_squelch(s):
            s = s.strip().lower()
            self.squelch = None if s in ("off", "no", "-") else float(s.replace(",", "."))
            self._cfg_live()

        def ask_rxgain(s):
            s = s.strip().lower()
            self.rxgain = None if s in ("a", "agc", "auto") else max(0, min(73, int(float(s.replace(",", ".")))))
            self._apply_rxgain()

        def ask_vol(s):
            self.volume = max(0.0, min(2.0, float(s.replace(",", ".")) / 100.0))
            self._cfg_live()

        def ask_bw(s):
            self.bw = abs(S.parse_freq(s, 1e3))
            self._cfg_live()

        def ask_fine(s):
            self.fine = S.parse_freq(s, 1.0)
            self._apply_fine()

        def mute():
            self.audio.muted = not self.audio.muted

        def set_dig_mode():
            self.mode, self.fine = "digital", 0.0
            self._retune()
            self._goto("dig")

        self.menus = {
            "main": [Key("FREQ", lambda: self._ask("FREQ MHZ", "%.6f" % (self.f / 1e6), lambda s: self.set_freq(S.parse_freq(s, 1e6)))),
                     Key("MODO", go("modo")),
                     Key("BANDA", lambda: self._ask("BANDA KHZ", "%g" % ((self.bw or DC.DEFAULT_BW.get(self.mode, 12500.0)) / 1e3), ask_bw)),
                     Key("AUDIO", go("audio")),
                     Key("DIGITALE", set_dig_mode, lambda: self.mode == "digital"),
                     Key("REGISTRA", go("rec")),
                     Key("VISTA", go("vista")),
                     Key(lambda: "PASSO " + fmt_hz(self.step), lambda: self._cycle_step(1))],
            "modo": [mode_key(m) for m in MODES],
            "audio": [Key("VOLUME", lambda: self._ask("VOLUME %", "%d" % round(self.volume * 100), ask_vol)),
                      Key(lambda: "SQL " + ("OFF" if self.squelch is None else "%+.0f" % self.squelch),
                          lambda: self._ask("SQUELCH DBFS (OFF)", "" if self.squelch is None else "%.0f" % self.squelch, ask_squelch)),
                      Key(lambda: "GUAD " + ("AGC" if self.rxgain is None else "%d" % self.rxgain),
                          lambda: self._ask("GUADAGNO RX DB 0-73 (A = AGC HW)", "A" if self.rxgain is None else "%d" % self.rxgain, ask_rxgain)),
                      Key(lambda: "AGC AUD " + ("ON" if self.agc else "OFF"), lambda: (setattr(self, "agc", not self.agc), self._cfg_live())),
                      Key(lambda: "DEENF %d" % self.deemph, lambda: (setattr(self, "deemph", 75.0 if self.deemph == 50.0 else 50.0), self._cfg_live())),
                      Key("TONO CW", lambda: self._ask("TONO CW HZ", "%.0f" % self.cw_tone,
                                                       lambda s: (setattr(self, "cw_tone", float(s)), self._cfg_live()))),
                      Key("MUTO", mute, lambda: self.audio.muted), back],
            "dig": [Key(lambda: "MOD " + self.dig["mod"].upper(), lambda: self._set_dig(mod=cyc(DIG_MODS, self.dig["mod"]))),
                    Key(lambda: "BAUD %g" % self.dig["baud"], lambda: self._ask("BAUD", "%g" % self.dig["baud"],
                                                                                lambda s: self._set_dig(baud=abs(S.parse_freq(s, 1.0))))),
                    Key(lambda: "ROLLOFF %.2f" % self.dig["beta"], lambda: self._ask("ROLLOFF 0-1", "%.2f" % self.dig["beta"],
                                                                                    lambda s: self._set_dig(beta=min(1.0, max(0.05, float(s.replace(",", "."))))))),
                    Key(lambda: "PRBS " + ("OFF" if self.dig["prbs"] is None else str(self.dig["prbs"])),
                        lambda: self._set_dig(prbs=cyc(PRBS, self.dig["prbs"]))),
                    Key("CENTRO", lambda: self._ask("FREQ MHZ", "%.6f" % (self.f / 1e6), lambda s: self.set_freq(S.parse_freq(s, 1e6)))),
                    Key("FINE", lambda: self._ask("SINTONIA FINE HZ", "%.0f" % self.fine, ask_fine)),
                    Key("REGISTRA", go("rec")), back],
            "rec": [Key("AUDIO WAV", self._rec_wav, lambda: self.wav is not None),
                    Key("IQ SIGMF", self._rec_iq, lambda: self.rec_iq),
                    Key("STOP", self._rec_stop), Key(), Key(), Key(), Key(), back],
            "vista": [Key(lambda: "RIF %+.0f" % self.ref, lambda: (setattr(self, "ref", self.ref + 10.0 if self.ref < -10 else -80.0), self._set_ylim())),
                      Key("FINE", lambda: self._ask("SINTONIA FINE HZ", "%.0f" % self.fine, ask_fine)),
                      Key("CENTRA", lambda: (setattr(self, "fine", 0.0), self._apply_fine())),
                      Key(lambda: "CRT " + ("ON" if self.crt.cfg.enabled else "OFF"),
                          lambda: (setattr(self.crt.cfg, "enabled", not self.crt.cfg.enabled), self.crt.refresh())),
                      Key(), Key(), Key(), back],
        }


def build_sim():
    """Mondo simulato: stazioni AM/NFM/WFM, ADS-B, telecomando EV1527 e QPSK (valori in conteggi, 0 dBFS = 2048)."""
    rng = np.random.default_rng(3)
    world = [(7.200e6, "am", dict(amp=0.2, tone=1000.0)), (145.5e6, "nfm", dict(amp=0.1, tone=1000.0, dev=3000.0)),
             ]
    frames = [(AD.make_ident(0xABCDEF, "TOR1234"), 112), (int("8D40621D58C382D690C8AC2863A7", 16), 112),
              (int("8D40621D58C386435CC412692AD6", 16), 112), (int("8D485020994409940838175B284F", 16), 112)]
    buf = AD.modulate(frames, 3.84e6, amp=0.4, spacing_us=100000, lead_us=20000, rng=rng, noise_db=25)
    buf = np.concatenate([buf, np.zeros(int(3.84e6 * 0.5) - len(buf) % int(3.84e6 * 0.5), np.complex64)])
    pul = RX.RF.gen_ev1527(0x5A5A5, 0b1100)
    x433 = RX.RF.pulses_to_iq(pul, 960e3, amp=0.3, rng=rng)
    x433 = np.concatenate([x433, np.zeros(int(960e3 * 0.8) - len(x433) % int(960e3 * 0.8))])
    bits = DG.prbs(2 * 40000, 9)
    dig = DG.mod_linear(bits, "qpsk", 10)
    dig = np.concatenate([np.zeros(500), dig, np.zeros(500)]).astype(np.complex64)

    def adsb_world(n, fs, t0, lo):
        return buf[(t0 + np.arange(n)) % len(buf)]

    def rem_world(n, fs, t0, lo):
        i = t0 + np.arange(n)
        return x433[i % len(x433)] * np.exp(2j * np.pi * (433.92e6 - lo) * i / fs)

    def dig_world(n, fs, t0, lo):
        i = np.arange(n) + t0
        return 0.3 * dig[i % len(dig)] * np.exp(2j * np.pi * (434e6 - lo) * i / fs)

    def gate(f0, fn):
        def g(n, fs, t0, lo):
            if abs(f0 - lo) < 0.45 * fs:
                return fn(n, fs, t0, lo)
            return np.zeros(n, np.complex64)
        return g

    import rds_gen
    station = rds_gen.RdsStation(960e3)

    def fm_world(n, fs, t0, lo):
        if abs(fs - 960e3) > 1:
            return np.zeros(n, np.complex64)
        i = np.arange(n) + t0
        return 0.1 * station.iq(n, t0) * np.exp(2j * np.pi * (100.0e6 - lo) * i / fs)

    world += [(100.0e6, "custom", gate(100.0e6, fm_world)), (1090e6, "custom", gate(1090e6, adsb_world)), (433.92e6, "custom", gate(433.92e6, rem_world)),
              (434e6, "custom", gate(434e6, dig_world))]

    class Sim(RC.SimRxSource):
        def get_samples(self, n, timeout=2.0, fresh=False):
            x = super().get_samples(n, timeout, fresh) * np.float32(2048.0)
            time.sleep(min(n / self.fs, 1.0))                # tempo reale
            return x.astype(np.complex64)

        def status(self):
            return {}

        def close(self):
            pass

    return Sim(world, noise_dbfs=-75)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ricevitore TornadoSDR (Tornado HP 9845C)")
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--sim", action="store_true", help="sorgente simulata, senza scheda")
    ap.add_argument("--freq", type=float, default=0.0, help="frequenza iniziale in Hz")
    ap.add_argument("--mode", default="", help="modo iniziale: " + " ".join(MODES + ("digital",)))
    ap.add_argument("--baud", type=float, default=0.0)
    ap.add_argument("--mod", default="", help="modulazione digitale: " + " ".join(DIG_MODS))
    ap.add_argument("--grab", default="", help="salva una schermata PNG dopo qualche secondo ed esce (prova)")
    ap.add_argument("--wait", type=float, default=4.0)
    ap.add_argument("--menu", default="main")
    args = ap.parse_args(argv)

    sys.setswitchinterval(0.001)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    H.apply_hp_theme(app)
    pg.setConfigOptions(antialias=False, background="k", foreground="w")
    app.setWindowIcon(BR.app_icon())
    splash = None
    if not args.grab:
        splash = BR.SplashScreen("0.1")
        splash.show()
        splash.set_progress(0.05)

    cfg = {} if args.grab else load_cfg()
    if args.freq:
        cfg["f"] = args.freq
    if args.mode:
        cfg["mode"] = args.mode
    if args.baud or args.mod:
        d = dict(cfg.get("dig", {}))
        if args.baud:
            d["baud"] = args.baud
        if args.mod:
            d["mod"] = args.mod
        cfg["dig"] = d
    if args.sim:
        src, label = build_sim(), "SIMULATA"
    else:
        try:
            src, label = RC.connect_board(args.ip, log=print), args.ip
        except Exception as e:  # noqa: BLE001
            print("Scheda non raggiungibile (%s): %s\nUso --sim per provare senza scheda." % (args.ip, e))
            return 2

    if splash:
        splash.run_to(0.5, 0.6)
    w = Main(src, label, cfg, args.sim)
    w.setWindowIcon(BR.app_icon())
    if args.grab:
        w.resize(1400, 860)
        w.show()
        w._goto(args.menu)
        w.start()

        def finish():
            w.grab().save(args.grab)
            print("schermata salvata:", args.grab)
            w.close()
            app.quit()

        QTimer.singleShot(int(args.wait * 1000), finish)
    else:
        if splash:
            splash.run_to(1.0, 1.4)
            splash.close()
        w.showMaximized()
        w.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
