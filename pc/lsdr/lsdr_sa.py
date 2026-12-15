"""Analizzatore di spettro TornadoSDR (PL 0.6 / FW 0.19) - GUI Tornado HP 9845C.
La scheda manda I/Q grezzi su UDP; FFT, finestre, rivelatori e medie sono sul PC (sa_core / dsp_pc).

Uso:  py lsdr_sa.py [--ip 192.168.50.2] [--sim] [--rate 30.72e6]
Tasti: F1-F8 softkey, Esc menu principale, F11 schermo intero, cifre = immissione del centro, clic = marcatore."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFileDialog, QVBoxLayout, QWidget

import dsp_pc as D
import hp9845 as H
import sa_core as S
from hp9845 import COL, Key

APP = "LibreSDR_Analizzatore"
SCALES = (1.0, 2.0, 5.0, 10.0, 20.0)
PERSIST_STEPS = (0.0, 0.2, 0.5, 1.0, 2.0, 5.0, 1e9)    # secondi; 0 = spenta, 1e9 = infinita
PW, PH = 1600, 640                                      # risoluzione del buffer di persistenza


def persist_label(t: float) -> str:
    return "OFF" if t <= 0 else "INF" if t >= 1e6 else "%g S" % t


def _persist_lut() -> np.ndarray:
    """Nuovo = giallo, poi verde, poi blu, poi nero: solo colori puri (intensita' quantizzata in 3 livelli)."""
    lut = np.zeros((256, 3), np.uint8)
    for i in range(256):
        v = i / 255.0
        lut[i] = (255, 255, 0) if v >= 0.66 else (0, 255, 0) if v >= 0.33 else (16, 16, 255) if v >= 0.12 else (0, 0, 0)
    return lut
WIN_SHORT = {"blackman-harris": "BH", "hann": "HANN", "flattop": "FLAT", "rect": "RETT", "hamming": "HAMM",
             "kaiser": "KAIS"}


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


def cycle(seq, cur, step=1):
    seq = list(seq)
    try:
        i = seq.index(cur)
    except ValueError:
        i = -1
    return seq[(i + step) % len(seq)]


# ------------------------------------------------------------------ acquisizione ---------------------------

class Acq(QObject):
    """Thread di acquisizione: applica i parametri alla sorgente e spazzola di continuo."""
    swept = Signal(object, object)
    msg = Signal(str, str)

    def __init__(self, source, params: S.Params):
        super().__init__()
        self.src = source
        self.an = S.Analyzer(source)
        self._p = params
        self._lock = threading.Lock()
        self._run = False
        self._paused = False
        self._applied = None
        self.min_period = 0.04                # al massimo 25 spazzolate/s
        self._thr: threading.Thread | None = None

    def start(self):
        self._run = True
        self._thr = threading.Thread(target=self._loop, name="acq", daemon=True)
        self._thr.start()

    def stop(self):
        self._run = False
        if self._thr:
            self._thr.join(3.0)

    def set_params(self, p: S.Params):
        with self._lock:
            self._p = p

    def pause(self, on: bool):
        self._paused = on

    @property
    def paused(self) -> bool:
        return self._paused

    def _loop(self):
        while self._run:
            if self._paused:
                time.sleep(0.05)
                continue
            with self._lock:
                p = self._p
            try:
                key = (p.center, p.agc, p.gain_db, p.rate)
                old = self._applied
                if old != key:
                    if old is None or p.rate != old[3]:
                        self.src.set_rate(p.rate)
                        self.an.reset()
                    if old is None or p.center != old[0]:
                        self.src.set_center(p.center)
                    if old is None or (p.agc, p.gain_db) != old[1:3]:
                        self.src.set_gain(p.agc, p.gain_db)
                    self._applied = key
                t_start = time.time()
                sw = self.an.sweep(p, 2.0)
                if sw is None:
                    self.msg.emit("NESSUN DATO DALLA SCHEDA (TIMEOUT)", "warn")
                    time.sleep(0.2)
                    continue
                self.swept.emit(sw, p)
                # limita la cadenza: lascia CPU al thread che riceve l'UDP (a 92 MB/s il GIL conta)
                rest = self.min_period - (time.time() - t_start)
                if rest > 0:
                    time.sleep(rest)
            except Exception as e:  # noqa: BLE001
                self.msg.emit("ERRORE: %s" % e, "err")
                time.sleep(0.5)


# ------------------------------------------------------------------ finestra -------------------------------

class Main(QWidget):
    def __init__(self, source, label: str, params: S.Params, cfg: dict):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - ANALIZZATORE DI SPETTRO TORNADOSDR")
        self.src, self.label, self.cfg = source, label, cfg
        self.p = params.clamped(source.fs)
        self.sw: S.Sweep | None = None
        self.trace_b = None
        self.show_b = False
        self.mkr_f: float | None = None
        self.mkr_track = False
        self._cb = None
        self._menu = "main"
        self._last_msg = ""
        self._nsw = 0
        self._t_rate = time.time()
        self._rate = 0.0
        self._t_status = 0.0
        self._grid_key = None
        self.persist = float(cfg.get("persist", 0.0))
        self._pbuf = None
        self._plast = time.time()
        self._lost_prev = (time.time(), 0)
        self._lost_rate = 0.0

        # --- widget ---
        self.header = H.TextLines(1)
        self.pw = pg.PlotWidget(background="#000000")
        self.info = H.TextLines(3)
        self.console = H.ConsoleView(4)
        self.prompt = H.PromptLine()
        self.sep = H.Separator()
        self.keys = H.SoftKeyBar()
        self.status = H.TextLines(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        for w in (self.header, self.pw, self.info, self.console, self.prompt, self.sep, self.keys, self.status):
            lay.addWidget(w)
        lay.setStretch(1, 1)

        self._build_plot()
        self._build_menus()
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("Esc"), self, activated=lambda: self._goto("main"))
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_full)

        crt = self.cfg.get("crt", {})
        self.crt = H.CrtOverlay(self, H.CrtSettings(**{k: v for k, v in crt.items()
                                                      if k in H.CrtSettings.__dataclass_fields__}))

        self.acq = Acq(source, self.p)
        self.acq.swept.connect(self._on_sweep)
        self.acq.msg.connect(self._on_msg)

        self._tick_header()
        QTimer(self, interval=1000, timeout=self._tick_header).start()
        self.prompt.set_hint("DIGITA UN VALORE PER IL CENTRO, OPPURE USA I SOFTKEY (F1-F8)")
        self._redraw_all()
        self._goto("main")
        self.log("TORNADOSDR ANALIZZATORE - %s" % self.label, "info")
        self.log("0 dBFS = TONO COMPLESSO CON I E Q DI AMPIEZZA 2048", "info")
        self.setFocus()

    # ---- avvio / arresto ----
    def start(self):
        try:
            self.src.start()
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE AVVIO SORGENTE: %s" % e, "err")
        self.acq.start()

    def closeEvent(self, ev):  # noqa: N802
        self.acq.stop()
        try:
            self.src.close()
        except Exception:
            pass
        c = self.crt.cfg
        save_cfg({"persist": self.persist, "params": self.p.to_dict(), "crt": {"enabled": c.enabled, "blur": c.blur, "glow": c.glow,
                                                      "scan": c.scan, "corner": c.corner}})
        super().closeEvent(ev)

    # ---- grafico ----
    def _build_plot(self):
        pi = self.pw.getPlotItem()
        for a in ("left", "bottom", "top", "right"):
            pi.hideAxis(a)
        pi.setMenuEnabled(False)
        pi.hideButtons()
        self.vb = pi.getViewBox()
        self.vb.setMouseEnabled(False, False)
        self.vb.setBorder(pg.mkPen("#FFFFFF", width=1))
        self.vb.disableAutoRange()
        try:
            self.vb.setDefaultPadding(0.0)
        except Exception:
            pass
        pi.layout.setContentsMargins(0, 0, 0, 0)
        self.pw.setCursor(Qt.CursorShape.CrossCursor)
        self.pw.setFrameShape(self.pw.Shape.NoFrame)
        self.img = pg.ImageItem(axisOrder="col-major")
        self.img.setLookupTable(_persist_lut())
        self.img.setLevels([0.0, 1.0])
        self.img.setZValue(-10)
        self.img.setVisible(False)
        self.vb.addItem(self.img)
        self.grid = pg.PlotDataItem(pen=pg.mkPen(COL["blue"], width=1, style=Qt.PenStyle.DotLine), connect="pairs")
        self.curve_b = pg.PlotDataItem(pen=pg.mkPen(COL["green"], width=1))
        self.curve_a = pg.PlotDataItem(pen=pg.mkPen(COL["yellow"], width=1.5))
        self.mk_line = pg.InfiniteLine(angle=90, pen=pg.mkPen(COL["magenta"], width=1))
        self.mk_dot = pg.ScatterPlotItem(size=11, symbol="d", pen=pg.mkPen(COL["magenta"]),
                                         brush=pg.mkBrush(COL["magenta"]))
        for it in (self.grid, self.curve_b, self.curve_a, self.mk_line, self.mk_dot):
            self.vb.addItem(it)
        self.mk_line.setVisible(False)
        self.labels: list[pg.TextItem] = []
        self.pw.scene().sigMouseClicked.connect(self._click)

    def _redraw_grid(self):
        p = self.p
        key = (p.span, p.ref_db, p.scale_db)
        if key == self._grid_key:
            return
        self._grid_key = key
        h = p.span / 2.0
        ymax, ymin = p.ref_db, p.ref_db - S.NDIV_Y * p.scale_db
        self._prect = QRectF(-h, ymin, p.span, ymax - ymin)
        self.img.setRect(self._prect)
        self._persist_clear()
        self.vb.setRange(xRange=(-h, h), yRange=(ymin, ymax), padding=0)
        gx, gy = [], []
        for i in range(1, S.NDIV_X):
            x = -h + p.span * i / S.NDIV_X
            gx += [x, x]
            gy += [ymin, ymax]
        for j in range(1, S.NDIV_Y):
            y = ymax - j * p.scale_db
            gx += [-h, h]
            gy += [y, y]
        self.grid.setData(np.array(gx), np.array(gy))
        for t in self.labels:
            self.vb.removeItem(t)
        self.labels = []
        f = H.screen_font(14)
        for j in range(S.NDIV_Y + 1):
            y = ymax - j * p.scale_db
            anchor = (0, 0) if j == 0 else (0, 1) if j == S.NDIV_Y else (0, 0.5)
            t = pg.TextItem("%g" % y, color=COL["white"], anchor=anchor)
            t.setFont(f)
            t.setPos(-h, y)
            self.vb.addItem(t)
            self.labels.append(t)

    def _redraw_all(self):
        self._redraw_grid()
        self._draw_b()
        self._info()

    def _draw_b(self):
        if self.trace_b is not None and self.show_b:
            fb, yb = self.trace_b
            ff, yy = S.reduce_for_display(fb - self.p.center, yb, max(self.pw.width(), 200))
            self.curve_b.setData(ff, yy)
        else:
            self.curve_b.setData([], [])

    # ---- persistenza ----
    def _persist_clear(self):
        self._pbuf = None
        self.img.setVisible(False)

    def _persist_set(self, t: float):
        self.persist = float(t)
        self._persist_clear()
        self.log("PERSISTENZA %s" % persist_label(self.persist), "info")

    def _persist_add(self, ff, yy, now):
        p = self.p
        if self._pbuf is None:
            self._pbuf = np.zeros((PW, PH), np.float32)
        dt = max(now - self._plast, 0.0)
        self._plast = now
        if self.persist < 1e6:
            self._pbuf *= math.exp(-dt / self.persist)
        h = p.span / 2.0
        ymax = p.ref_db
        ymin = ymax - S.NDIV_Y * p.scale_db
        fx, fy = S.reduce_for_display(ff, yy, PW)
        cols = np.clip(((fx + h) / p.span * (PW - 1)).astype(np.int64), 0, PW - 1)
        rows = np.clip(((fy - ymin) / (ymax - ymin) * (PH - 1)).astype(np.int64), 0, PH - 1)
        c0, c1 = int(cols.min()), int(cols.max())
        if c1 <= c0:
            return
        allc = np.arange(c0, c1 + 1)
        r = np.interp(allc, cols, rows).astype(np.int64)
        lo, hi = np.minimum(r[1:], r[:-1]), np.maximum(r[1:], r[:-1])
        d = np.zeros((len(allc), PH + 1), np.int16)
        idx = np.arange(len(allc) - 1) + 1
        d[idx, lo] += 1
        d[idx, hi + 1] -= 1
        d[0, r[0]] += 1
        d[0, r[0] + 1] -= 1
        hit = np.cumsum(d, axis=1)[:, :PH] > 0
        self._pbuf[c0:c1 + 1] = np.maximum(self._pbuf[c0:c1 + 1], hit)
        self.img.setImage(self._pbuf, autoLevels=False)
        self.img.setRect(self._prect)
        self.img.setVisible(True)

    def _click(self, ev):
        if self.sw is None or ev.button() != Qt.MouseButton.LeftButton:
            return
        if not self.vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        x = self.vb.mapSceneToView(ev.scenePos()).x()
        self.mkr_track = False
        self.mkr_f = x + self.p.center
        self._update_marker()
        self._info()

    # ---- dati ----
    def _same_view(self, p: S.Params) -> bool:
        return p.center == self.p.center and p.span == self.p.span and p.rate == self.p.rate

    def _on_sweep(self, sw: S.Sweep, p: S.Params):
        if not self._same_view(p):
            return
        self.sw = sw
        self._nsw += 1
        now = time.time()
        if now - self._t_rate >= 1.0:
            self._rate = self._nsw / (now - self._t_rate)
            self._nsw, self._t_rate = 0, now
        ff, yy = S.reduce_for_display(sw.f - p.center, sw.y, max(self.pw.width(), 200))
        self.curve_a.setData(ff, yy)
        if self.persist > 0:
            self._persist_add(ff, yy, now)
        if self.mkr_track:
            self.mkr_f = float(sw.f[S.peak_index(sw.y)])
        self._update_marker()
        self._info()
        if now - self._t_status > 0.25:
            self._t_status = now
            self._status()

    def _on_msg(self, text: str, kind: str):
        if text != self._last_msg:
            self._last_msg = text
            self.log(text, kind)

    def _marker_bin(self):
        if self.sw is None or self.mkr_f is None:
            return None
        i = int(np.argmin(np.abs(self.sw.f - self.mkr_f)))
        return i

    def _update_marker(self):
        i = self._marker_bin()
        if i is None:
            self.mk_line.setVisible(False)
            self.mk_dot.setData([], [])
            return
        x = float(self.sw.f[i] - self.p.center)
        self.mk_line.setValue(x)
        self.mk_line.setVisible(True)
        self.mk_dot.setData([x], [float(self.sw.y[i])])

    # ---- testo ----
    def log(self, text: str, kind: str = "info"):
        self.console.log(text, kind)

    def _tick_header(self):
        t = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  ANALIZZATORE DI SPETTRO TORNADOSDR  ", "white"),
                                 ("PL 0.6 / FW 0.19   ", "cyan"), ("UTC %s" % t, "yellow")])

    def _info(self):
        p = self.p
        plan = S.make_plan(p, self.src.fs)
        rbw_s = S.fmt_hz(plan.rbw, 2) + (" (AUTO)" if plan.rbw_auto else "")
        self.info.set_line(0, [("CENTRO ", "white"), (S.fmt_hz(p.center), "yellow"), ("   SPAN ", "white"),
                               (S.fmt_hz(p.span, 3), "yellow"), ("   RBW ", "white"), (rbw_s, "yellow"),
                               ("   FFT ", "white"), ("%d" % plan.nfft, "yellow")])
        gain = "AGC" if p.agc else "%d DB" % p.gain_db
        self.info.set_line(1, [("RIF ", "white"), ("%g DBFS" % p.ref_db, "yellow"), ("   %g DB/DIV" % p.scale_db, "yellow"),
                               ("   FIN ", "white"), (WIN_SHORT.get(p.window, p.window.upper()), "yellow"),
                               ("   RIV ", "white"), (p.detector.upper(), "yellow"), ("   MEDIA ", "white"),
                               (p.avg_mode.upper() + (" %d" % p.avg_n if p.avg_mode in ("lin", "exp") else ""), "yellow"),
                               ("   GAIN ", "white"), (gain, "yellow"),
                               ("   PERS ", "white"), (persist_label(self.persist), "yellow"),
                               ("   TRACCIA B ", "white"), ("ON" if self.show_b else "OFF", "green")])
        i = self._marker_bin()
        if i is None:
            self.info.set_line(2, [("MKR ", "magenta"), ("---", "white")])
        else:
            pk = float(np.max(self.sw.y))
            self.info.set_line(2, [("MKR ", "magenta"), (S.fmt_hz(float(self.sw.f[i])), "magenta"), ("   ", "white"),
                                   ("%.1f DBFS" % float(self.sw.y[i]), "magenta"),
                                   ("   (PICCO %.1f DBFS)" % pk, "white"),
                                   ("   PAUSA" if self.acq.paused else "", "red")])

    def _status(self):
        parts = [(" SORGENTE ", "white"), (self.label, "cyan"), ("   FS ", "white"),
                 ("%.2f MS/s" % (self.src.fs / 1e6), "yellow"), ("   %.1f SPAZZ/S" % self._rate, "green")]
        if self.sw is not None:
            clip = self.sw.clip
            parts += [("   CLIP ", "white"), ("%.2f%%" % (100 * clip), "red" if clip > 1e-3 else "green"),
                      ("   RMS ", "white"), ("%.1f DBFS" % self.sw.rms_dbfs, "yellow")]
        try:
            st = self.src.status()
            if "lost_dgrams" in st:
                bad = st["lost_dgrams"] + st["seq_err"] + st["gap_err"]
                t = time.time()
                if t - self._lost_prev[0] >= 1.0:
                    self._lost_rate = (bad - self._lost_prev[1]) / (t - self._lost_prev[0])
                    self._lost_prev = (t, bad)
                parts += [("   %.0f MB/S" % st["MB/s"], "white"),
                          ("   PERDITE %.0f/S (TOT %d)" % (self._lost_rate, bad), "red" if self._lost_rate > 0 else "green")]
        except Exception:
            pass
        self.status.set_line(0, parts)

    # ---- parametri ----
    def _set(self, **kw):
        old = self.p
        p = replace(self.p, **kw).clamped(self.src.fs)
        if p == old:
            return
        self.p = p
        if (p.center, p.span, p.rate) != (old.center, old.span, old.rate):
            self.curve_a.setData([], [])
            self._persist_clear()
            self.sw = None if p.rate != old.rate or p.center != old.center else self.sw
            if self.sw is None:
                self.mk_line.setVisible(False)
                self.mk_dot.setData([], [])
        self.acq.set_params(p)
        self._redraw_all()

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
            self._ask("CENTRO MHZ", t, lambda s: self._set(center=S.parse_freq(s, 1e6)))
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

    def _build_menus(self):
        P = lambda: self.p  # noqa: E731
        back = Key("INDIETRO", lambda: self._goto("main"))
        go = lambda n: (lambda: self._goto(n))  # noqa: E731
        fsr = lambda: self.src.fs  # noqa: E731

        def step_center(sign):
            self._set(center=P().center + sign * P().span / 2)

        def set_span(v):
            self._set(span=min(max(v, 1e3), fsr()))

        def auto_ref():
            if self.sw is None:
                return
            top = float(np.max(self.sw.y))
            self._set(ref_db=min(20.0, (math.floor(top / 10.0) + 1) * 10.0))

        def peak_once():
            if self.sw is not None:
                self.mkr_track = False
                self.mkr_f = float(self.sw.f[S.peak_index(self.sw.y)])
                self._update_marker()

        def peak_next(d):
            i = self._marker_bin()
            if i is None:
                peak_once()
                return
            j = S.next_peak(self.sw.y, i, d)
            if j is None:
                self.log("NESSUN ALTRO PICCO", "warn")
                return
            self.mkr_track = False
            self.mkr_f = float(self.sw.f[j])
            self._update_marker()

        def mkr_center():
            if self.mkr_f is not None:
                self._set(center=self.mkr_f)

        def mkr_ref():
            i = self._marker_bin()
            if i is not None:
                self._set(ref_db=min(20.0, math.ceil(float(self.sw.y[i]) / P().scale_db) * P().scale_db))

        def mkr_off():
            self.mkr_f, self.mkr_track = None, False
            self._update_marker()

        def track_toggle():
            self.mkr_track = not self.mkr_track
            if self.mkr_track and self.sw is not None:
                self.mkr_f = float(self.sw.f[S.peak_index(self.sw.y)])
            self._update_marker()

        def store_b():
            if self.sw is not None:
                self.trace_b = (self.sw.f.copy(), self.sw.y.copy())
                self.show_b = True
                self._draw_b()
                self.log("TRACCIA B MEMORIZZATA", "ok")

        def toggle_b():
            self.show_b = not self.show_b and self.trace_b is not None
            self._draw_b()

        def clear_b():
            self.trace_b, self.show_b = None, False
            self._draw_b()

        def pause():
            self.acq.pause(not self.acq.paused)

        def set_rate():
            r = cycle(S.RATES, P().rate)
            self.log("RATE %.2f MS/S" % (r / 1e6), "info")
            self._set(rate=r, span=min(P().span, r))

        def set_agc():
            self._set(agc=not P().agc)

        def save_csv():
            if self.sw is None:
                self.log("NESSUNA TRACCIA DA SALVARE", "warn")
                return
            name = "sa_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S")
            start = str(Path(self.cfg.get("dir", str(Path.home() / "Documents"))) / name)
            path, _ = QFileDialog.getSaveFileName(self, "SALVA TRACCIA CSV", start, "CSV (*.csv)")
            if path:
                S.save_csv(path, self.sw, self.p)
                self.cfg["dir"] = str(Path(path).parent)
                self.log("SALVATO %s" % path, "ok")

        def save_png():
            name = "sa_%s.png" % datetime.now().strftime("%Y%m%d_%H%M%S")
            start = str(Path(self.cfg.get("dir", str(Path.home() / "Documents"))) / name)
            path, _ = QFileDialog.getSaveFileName(self, "SALVA SCHERMATA", start, "PNG (*.png)")
            if path:
                self.grab().save(path)
                self.log("SALVATO %s" % path, "ok")

        def crt_toggle():
            self.crt.cfg.enabled = not self.crt.cfg.enabled
            self.crt.update()

        def crt_cycle():
            c = self.crt.cfg
            c.blur = c.glow = cycle((0.0, 0.25, 0.5, 0.9), round(c.blur, 2))
            c.corner = 0.5 if c.blur else 0.0
            self.crt.refresh()

        def open_syn():
            import lsdr_syn
            if getattr(self, "_syn", None) is None:
                self._syn = lsdr_syn.SynWindow(self.src, self.label)
                self._syn.resize(1280, 640)
            self._syn.show()
            self._syn.raise_()
            self._syn.activateWindow()

        def open_fir():
            import fir_panel
            if getattr(self, "_fir", None) is None:
                self._fir = fir_panel.FirWindow(self.src, self.label)
                self._fir.resize(1280, 800)
            self._fir.show()
            self._fir.raise_()
            self._fir.activateWindow()

        self.menus = {
            "main": [Key("CENTRO", go("centro")), Key("SPAN", go("span")), Key("RBW", go("rbw")),
                     Key("LIVELLO", go("livello")), Key("TRACCIA", go("traccia")), Key("MARKER", go("marker")),
                     Key("RX", go("rx")), Key("SISTEMA", go("sistema"))],
            "centro": [Key("IMMETTI", lambda: self._ask("CENTRO MHZ", "", lambda s: self._set(center=S.parse_freq(s, 1e6)))),
                       Key("CF -SPAN/2", lambda: step_center(-1)), Key("CF +SPAN/2", lambda: step_center(+1)),
                       Key("CF=MARKER", mkr_center), Key(), Key(), Key(), back],
            "span": [Key("IMMETTI", lambda: self._ask("SPAN MHZ", "", lambda s: set_span(S.parse_freq(s, 1e6)))),
                     Key("ZOOM IN", lambda: set_span(P().span / 2)), Key("ZOOM OUT", lambda: set_span(P().span * 2)),
                     Key("SPAN MAX", lambda: set_span(fsr())), Key("1 MHZ", lambda: set_span(1e6)),
                     Key("100 KHZ", lambda: set_span(1e5)), Key(), back],
            "rbw": [Key("IMMETTI", lambda: self._ask("RBW KHZ", "", lambda s: self._set(rbw=S.parse_freq(s, 1e3)))),
                    Key(lambda: "AUTO", lambda: self._set(rbw=0.0), lambda: P().rbw <= 0),
                    Key("RBW x2", lambda: self._set(rbw=(S.make_plan(P(), fsr()).rbw * 2))),
                    Key("RBW /2", lambda: self._set(rbw=(S.make_plan(P(), fsr()).rbw / 2))),
                    Key(lambda: "FIN:" + WIN_SHORT.get(P().window, P().window.upper()),
                        lambda: self._set(window=cycle(D.WINDOWS, P().window))), Key(), Key(), back],
            "livello": [Key("RIF IMMETTI", lambda: self._ask("RIF DBFS", "", lambda s: self._set(ref_db=S.parse_db(s)))),
                        Key("RIF +10", lambda: self._set(ref_db=P().ref_db + 10)),
                        Key("RIF -10", lambda: self._set(ref_db=P().ref_db - 10)),
                        Key(lambda: "%g DB/DIV" % P().scale_db, lambda: self._set(scale_db=cycle(SCALES, P().scale_db))),
                        Key("RIF AUTO", auto_ref), Key(), Key(), back],
            "traccia": [Key(lambda: "RIV:" + P().detector.upper(), lambda: self._set(detector=cycle(D.DETECTORS, P().detector))),
                        Key(lambda: "MEDIA:" + P().avg_mode.upper(),
                            lambda: self._set(avg_mode=cycle(D.TraceAverager.MODES, P().avg_mode)),
                            lambda: P().avg_mode != "off"),
                        Key(lambda: "N MEDIE %d" % P().avg_n,
                            lambda: self._ask("N MEDIE", "", lambda s: self._set(avg_n=int(float(s))))),
                        Key(lambda: "PERS:" + persist_label(self.persist),
                            lambda: self._persist_set(cycle(PERSIST_STEPS, self.persist)), lambda: self.persist > 0),
                        Key("PERS SECONDI", lambda: self._ask("PERSISTENZA SECONDI (0=OFF, 0 INF=999)", "",
                                                              lambda s: self._persist_set(
                                                                  0.0 if float(s.replace(",", ".")) <= 0 else
                                                                  1e9 if float(s.replace(",", ".")) >= 999 else
                                                                  float(s.replace(",", "."))))),
                        Key("TRACCIA B >", go("tracb")),
                        Key(lambda: "PAUSA" if not self.acq.paused else "RIPRENDI", pause, lambda: self.acq.paused), back],
            "tracb": [Key("MEMORIZZA B", store_b), Key(lambda: "MOSTRA B", toggle_b, lambda: self.show_b),
                      Key("CANCELLA B", clear_b), Key("PULISCI PERS", self._persist_clear), Key(), Key(), Key(),
                      Key("INDIETRO", go("traccia"))],
            "marker": [Key("PICCO", peak_once), Key("PICCO TRACK", track_toggle, lambda: self.mkr_track),
                       Key("< PICCO", lambda: peak_next(-1)), Key("PICCO >", lambda: peak_next(+1)),
                       Key("MKR->CENTRO", mkr_center), Key("MKR->RIF", mkr_ref), Key("MKR OFF", mkr_off), back],
            "rx": [Key(lambda: "GAIN %d DB" % P().gain_db,
                       lambda: self._ask("GAIN DB", "", lambda s: self._set(agc=False, gain_db=int(S.parse_db(s))))),
                   Key(lambda: "AGC", set_agc, lambda: P().agc),
                   Key(lambda: "RATE %.2f" % (P().rate / 1e6), set_rate), Key(), Key(), Key(), Key(), back],
            "sistema": [Key("SALVA CSV", save_csv), Key("SALVA PNG", save_png),
                        Key(lambda: "CRT", crt_toggle, lambda: self.crt.cfg.enabled), Key("CRT FUOCO", crt_cycle),
                        Key("SCHERMO INT.", self._toggle_full), Key("FIR", open_fir), Key("SINOTTICO", open_syn), back],
        }


# ------------------------------------------------------------------ avvio ----------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Analizzatore di spettro TornadoSDR (Tornado HP 9845C)")
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--sim", action="store_true", help="sorgente simulata, senza scheda")
    ap.add_argument("--rate", type=float, default=0.0, help="frequenza di campionamento in Hz")
    ap.add_argument("--grab", default="", help="salva una schermata PNG dopo qualche spazzolata ed esce (prova)")
    ap.add_argument("--menu", default="main")
    ap.add_argument("--persist", type=float, default=-1.0, help="persistenza in secondi (prova)")
    args = ap.parse_args(argv)

    sys.setswitchinterval(0.001)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    H.apply_hp_theme(app)
    pg.setConfigOptions(antialias=False, background="k", foreground="w")

    cfg = load_cfg()
    params = S.Params.from_dict(cfg.get("params", {}))
    if args.rate:
        params.rate = args.rate
    if params.rate not in S.RATES:
        params.rate = S.DEFAULT_FS
    params = params.clamped(params.rate)

    if args.sim:
        src, label = S.SimSource(fs=params.rate), "SIMULATA"
    else:
        try:
            src, label = S.BoardSource.connect(args.ip, params.rate, log=print), args.ip
        except Exception as e:  # noqa: BLE001
            print("Scheda non raggiungibile (%s): %s\nUso --sim per provare senza scheda." % (args.ip, e))
            return 2

    w = Main(src, label, params, cfg)
    if args.persist >= 0:
        w.persist = args.persist
    if args.grab:
        w.resize(1280, 800)
        w.show()
        w._goto(args.menu)
        w.start()

        def shot():
            w._ask("CENTRO MHZ", "433.92", lambda s: None) if args.menu == "prompt" else None
            peak = w.keys._keys  # noqa: F841
            w.mkr_track = True
            QTimer.singleShot(400, finish)

        def finish():
            w.grab().save(args.grab)
            print("schermata salvata:", args.grab)
            w.close()
            app.quit()

        QTimer.singleShot(2500, shot)
    else:
        w.showMaximized()
        w.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
