"""LibreSDR - analizzatore di spettro (app PC, stile Tornado Suite).

Collegamento via Ethernet alla LibreSDR con il firmware bare-metal (>= 0.13). La FFT, le finestre, le medie
(VBW) e i rivelatori girano nella FPGA; il PC riceve solo le tracce gia' pronte, in streaming UDP.
Pagina "Sinottico FPGA": schema a blocchi della catena, ogni blocco configurabile a mano.

Avvio (Windows):  py lsdr_sa.py
Requisiti:        pip install PySide6 pyqtgraph numpy
"""
from __future__ import annotations

import csv
import os
import sys
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QStatusBar, QTabWidget,
    QToolBar, QVBoxLayout,
)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lsdr_net import PKT_TRACE, LibreSDR, StreamRx  # noqa: E402
import sa_engine as E  # noqa: E402
from tornado_ui import MONO_FAMILY, P, TRACE_COLORS, Card, dim, h2, icon, run_app, settings, style_pyqtgraph  # noqa: E402,F401

APP_NAME = "LibreSDR Analizzatore"
APP_VERSION = "0.2"

RBW_CHOICES = (0, 10, 30, 100, 300, 1e3, 3e3, 10e3, 30e3, 100e3, 300e3)
VBW_CHOICES = (0, 1, 3, 10, 30, 100, 300, 1e3, 3e3, 10e3, 30e3)
DIV_CHOICES = (1, 2, 5, 10, 20)


def hz_label(v: float) -> str:
    if v == 0:
        return "Auto"
    if v >= 1e6:
        return "%g MHz" % (v / 1e6)
    if v >= 1e3:
        return "%g kHz" % (v / 1e3)
    return "%g Hz" % v


# ---------------------------------------------------------------------------------------------------------
class TraceWorker(QThread):
    """Riceve le tracce dallo streaming UDP e passa all'interfaccia solo la piu' recente."""
    trace = Signal(object, int, int)          # valori u16 (ordine naturale), blocco FFT, blocchi accumulati
    stats = Signal(dict)

    def __init__(self, rx: StreamRx) -> None:
        super().__init__()
        self.rx = rx
        self._run = True

    def stop(self) -> None:
        self._run = False
        self.wait(2000)

    def run(self) -> None:
        last_emit = 0.0
        latest = None
        n_tr = 0
        t_stat = time.perf_counter()
        while self._run:
            try:
                pkts = self.rx.poll(0.05)
            except Exception as e:  # noqa: BLE001
                self.stats.emit({"error": str(e)})
                break
            for p in pkts:
                if p["type"] == PKT_TRACE:
                    latest = p
                    n_tr += 1
            now = time.perf_counter()
            if latest is not None and now - last_emit >= 0.03:
                d = latest["db"] * 256.0                    # il parser restituisce dB: torno ai valori grezzi
                self.trace.emit(d.astype(np.uint16), latest["blk"], latest["n"])
                latest = None
                last_emit = now
            if now - t_stat >= 1.0:
                self.stats.emit({"rate": n_tr / (now - t_stat), "lost": self.rx.lost_dgrams,
                                 "dgrams": self.rx.dgrams, "lost_pl": self.rx.parser.lost_tr})
                n_tr = 0
                t_stat = now


# ---------------------------------------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.resize(1500, 900)
        self.sdr: LibreSDR | None = None
        self.an: E.Analyzer | None = None
        self.worker: TraceWorker | None = None
        self.rx: StreamRx | None = None
        self.plan: E.Plan | None = None
        self.running = False
        self.last_db: np.ndarray | None = None
        self.last_f: np.ndarray | None = None
        self.lo_err = 0.0
        self._auto_y = True
        self._loading = True

        self._build_toolbar()
        self._build_body()
        self.setStatusBar(QStatusBar())
        self.stat_lbl = QLabel("")
        self.statusBar().addPermanentWidget(self.stat_lbl)
        self.statusBar().showMessage("Pronto")

        self.reapply = QTimer(self)
        self.reapply.setSingleShot(True)
        self.reapply.setInterval(300)
        self.reapply.timeout.connect(self._reconfigure)

        self._load_settings()
        self._loading = False
        self._update_info()

    # --- costruzione -------------------------------------------------------------------------------
    def _build_toolbar(self) -> None:
        tb = QToolBar("Principale")
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addWidget(QLabel(" Indirizzo  "))
        self.ip = QLineEdit("192.168.50.2")
        self.ip.setFixedWidth(140)
        tb.addWidget(self.ip)
        self.act_conn = QAction(icon("link"), "Connetti", self)
        self.act_conn.triggered.connect(self.on_connect)
        tb.addAction(self.act_conn)
        tb.addSeparator()
        self.act_peak = QAction(icon("flag"), "Marker sul picco", self)
        self.act_peak.setCheckable(True)
        self.act_peak.setChecked(True)
        self.act_peak.toggled.connect(lambda _: self._draw_marker())
        tb.addAction(self.act_peak)
        self.act_restart = QAction(icon("undo"), "Riparti traccia", self)
        self.act_restart.triggered.connect(self.on_restart_trace)
        tb.addAction(self.act_restart)
        self.act_autoy = QAction(icon("zoom_in"), "Scala automatica", self)
        self.act_autoy.setToolTip("Adatta l'asse verticale alla traccia (rumore e picco)")
        self.act_autoy.triggered.connect(self.on_auto_y)
        tb.addAction(self.act_autoy)
        self.act_save = QAction(icon("export"), "Salva traccia…", self)
        self.act_save.triggered.connect(self.on_save)
        tb.addAction(self.act_save)

    def _spin(self, lo: float, hi: float, dec: int, step: float, suffix: str) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(dec)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        s.valueChanged.connect(self._changed)
        return s

    def _combo(self, items) -> QComboBox:
        c = QComboBox()
        c.addItems(items)
        c.currentIndexChanged.connect(self._changed)
        return c

    def _build_body(self) -> None:
        from sa_synoptic import SynopticPage
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.setCentralWidget(self.tabs)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.tabs.addTab(split, icon("chart"), "Analizzatore")
        self.syn = SynopticPage(self)
        self.tabs.addTab(self.syn, icon("layers"), "Sinottico FPGA")
        self.tabs.currentChanged.connect(self._tab_changed)

        # pannello laterale
        side = Card()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 12, 14, 12)

        sv.addWidget(h2("Frequenza"))
        f = QFormLayout()
        self.center = self._spin(E.LO_MIN / 1e6, E.LO_MAX / 1e6, 6, 0.1, " MHz")
        self.span = self._spin(E.SPAN_MIN / 1e3, E.SPAN_MAX / 1e3, 3, 100, " kHz")
        f.addRow("Centro", self.center)
        f.addRow("Span", self.span)
        sv.addLayout(f)
        self.startstop = dim("")
        sv.addWidget(self.startstop)

        sv.addWidget(h2("Risoluzione"))
        f = QFormLayout()
        self.rbw = self._combo([hz_label(v) for v in RBW_CHOICES])
        self.vbw = self._combo([hz_label(v) for v in VBW_CHOICES])
        self.win = self._combo(list(E.WINDOWS))
        f.addRow("RBW", self.rbw)
        f.addRow("VBW", self.vbw)
        f.addRow("Finestra", self.win)
        sv.addLayout(f)

        sv.addWidget(h2("Traccia"))
        f = QFormLayout()
        self.mode = self._combo(list(E.TRACE_MODES))
        f.addRow("Rivelatore", self.mode)
        sv.addLayout(f)

        sv.addWidget(h2("Ingresso"))
        f = QFormLayout()
        self.gain = QSpinBox()
        self.gain.setRange(-3, 71)
        self.gain.setSuffix(" dB")
        self.gain.setKeyboardTracking(False)
        self.gain.valueChanged.connect(self._changed)
        self.agc = QCheckBox("AGC")
        self.agc.toggled.connect(self._changed)
        row = QHBoxLayout()
        row.addWidget(self.gain, 1)
        row.addWidget(self.agc)
        f.addRow("Guadagno RX", row)
        sv.addLayout(f)

        sv.addWidget(h2("Asse verticale"))
        f = QFormLayout()
        self.ref = QDoubleSpinBox()
        self.ref.setRange(-200, 50)
        self.ref.setDecimals(1)
        self.ref.setSuffix(" dBFS")
        self.ref.valueChanged.connect(self._yaxis)
        self.div = QComboBox()
        self.div.addItems(["%d dB/div" % d for d in DIV_CHOICES])
        self.div.currentIndexChanged.connect(self._yaxis)
        f.addRow("Riferimento", self.ref)
        f.addRow("Scala", self.div)
        sv.addLayout(f)

        sv.addSpacing(8)
        self.btn = QPushButton("  Avvia")
        self.btn.setProperty("primary", True)
        self.btn.setIcon(icon("play", P.on_accent, 18))
        self.btn.clicked.connect(self.on_startstop)
        sv.addWidget(self.btn)

        sv.addSpacing(8)
        sv.addWidget(h2("Configurazione"))
        self.info = QLabel("")
        self.info.setWordWrap(True)
        self.info.setStyleSheet("font-family: %s;" % MONO_FAMILY)
        sv.addWidget(self.info)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: %s;" % P.accent)
        sv.addWidget(self.note)
        sv.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(side)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMinimumWidth(330)

        # area del grafico
        work = Card()
        wv = QVBoxLayout(work)
        wv.setContentsMargins(14, 12, 14, 12)
        top = QHBoxLayout()
        top.addWidget(h2("Spettro"))
        top.addStretch(1)
        self.marker_lbl = QLabel("")
        self.marker_lbl.setStyleSheet("font-family: %s;" % MONO_FAMILY)
        top.addWidget(self.marker_lbl)
        wv.addLayout(top)

        pg.setConfigOptions(antialias=False)
        self.plot = pg.PlotWidget()
        style_pyqtgraph(self.plot)
        self.plot.setLabel("bottom", "Frequenza", units="Hz")
        self.plot.setLabel("left", "Livello", units="dBFS")
        self.plot.getAxis("left").enableAutoSIPrefix(False)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.hideButtons()
        self.curve = self.plot.plot(pen=pg.mkPen(TRACE_COLORS[0], width=1))
        self.mk = pg.ScatterPlotItem(size=9, brush=pg.mkBrush("#ffffff"), pen=pg.mkPen(TRACE_COLORS[0]))
        self.plot.addItem(self.mk)
        wv.addWidget(self.plot, 1)

        split.addWidget(scroll)
        split.addWidget(work)
        split.setStretchFactor(1, 1)
        split.setSizes([340, 1160])

    # --- impostazioni ------------------------------------------------------------------------------
    def _settings_obj(self) -> E.Settings:
        return E.Settings(
            center_hz=self.center.value() * 1e6, span_hz=self.span.value() * 1e3,
            rbw_hz=RBW_CHOICES[self.rbw.currentIndex()], vbw_hz=VBW_CHOICES[self.vbw.currentIndex()],
            trace_mode=self.mode.currentIndex(), window=self.win.currentIndex(),
            gain_db=self.gain.value(), agc=self.agc.isChecked())

    def _load_settings(self) -> None:
        q = settings()
        self.ip.setText(str(q.value("ip", "192.168.50.2")))
        self.center.setValue(float(q.value("center_mhz", 433.92)))
        self.span.setValue(float(q.value("span_khz", 2000.0)))
        self.rbw.setCurrentIndex(int(q.value("rbw", 0)))
        self.vbw.setCurrentIndex(int(q.value("vbw", 0)))
        self.win.setCurrentIndex(int(q.value("win", E.WIN_BH4)))
        self.mode.setCurrentIndex(int(q.value("mode", E.TR_LIVE)))
        self.gain.setValue(int(q.value("gain", 40)))
        self.agc.setChecked(str(q.value("agc", "false")).lower() == "true")
        self.ref.setValue(float(q.value("ref", 0.0)))
        self.div.setCurrentIndex(int(q.value("div", 3)))
        self._yaxis()

    def _save_settings(self) -> None:
        q = settings()
        q.setValue("ip", self.ip.text().strip())
        q.setValue("center_mhz", self.center.value())
        q.setValue("span_khz", self.span.value())
        q.setValue("rbw", self.rbw.currentIndex())
        q.setValue("vbw", self.vbw.currentIndex())
        q.setValue("win", self.win.currentIndex())
        q.setValue("mode", self.mode.currentIndex())
        q.setValue("gain", self.gain.value())
        q.setValue("agc", self.agc.isChecked())
        q.setValue("ref", self.ref.value())
        q.setValue("div", self.div.currentIndex())

    # --- eventi --------------------------------------------------------------------------------------
    def _changed(self, *_) -> None:
        if self._loading:
            return
        self.gain.setEnabled(not self.agc.isChecked())
        self._update_info()
        if self.running:
            self.reapply.start()

    def _yaxis(self, *_) -> None:
        d = DIV_CHOICES[self.div.currentIndex()] if self.div.currentIndex() >= 0 else 10
        ref = self.ref.value()
        self.plot.setYRange(ref - 10 * d, ref, padding=0)
        self.plot.getAxis("left").setTickSpacing(major=d, minor=d)

    def _update_info(self) -> None:
        s = self._settings_obj()
        p = E.make_plan(s)
        self.startstop.setText("Inizio %s   Fine %s" % (E.fmt_hz(s.center_hz - p.span_hz / 2),
                                                        E.fmt_hz(s.center_hz + p.span_hz / 2)))
        self.info.setText(
            "%s\nfs FFT   %s\nN        %d\nRBW      %s\nVBW      %s\nmedia K  %d\ntracce   1 ogni %d blocchi" %
            ("campioni grezzi" if p.raw else "DDC, CIC R = %d, semibanda /2" % p.r,
             E.fmt_hz(p.fs_fft).replace("Hz", "S/s"), p.n, E.fmt_hz(p.rbw),
             E.fmt_hz(p.vbw) if p.k > 1 else "nessuna media", p.k, p.trace_decim))
        if p.lo_offset:
            self.info.setText(self.info.text() + "\nLO       %s (%+.3f MHz)" %
                              (E.fmt_hz(s.center_hz + p.lo_offset), p.lo_offset / 1e6))
        self.note.setText(E.rbw_note(p))

    def on_connect(self) -> None:
        self._stop_all()
        self.syn.shutdown_stream()
        ip = self.ip.text().strip()
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if self.sdr is not None:
                self.sdr.close()
            self.sdr = LibreSDR(ip)
            inf = self.sdr.info()
            self.an = E.Analyzer(self.sdr)
            self.an.prepare(log=lambda m: (self.statusBar().showMessage(m), QApplication.processEvents()))
            self.statusBar().showMessage("Connesso a %s: firmware %s, PL %s" % (ip, inf["fw"], inf["pl_version"]))
            if self.tabs.currentWidget() is self.syn:
                self.syn.on_shown()
        except Exception as e:  # noqa: BLE001
            self.sdr = None
            self.an = None
            self.statusBar().showMessage("Connessione non riuscita")
            QMessageBox.warning(self, APP_NAME, "Connessione a %s non riuscita:\n%s" % (ip, e))
        finally:
            QGuiApplication.restoreOverrideCursor()

    def on_startstop(self) -> None:
        if self.running:
            self._stop_all()
            return
        if self.an is None:
            self.on_connect()
            if self.an is None:
                return
        self.running = True
        self.btn.setText("  Ferma")
        self.btn.setIcon(icon("stop", P.on_accent, 18))
        self._reconfigure()

    def _stop_worker(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        if self.rx is not None:
            self.rx.close()
            self.rx = None

    def _stop_all(self) -> None:
        self.reapply.stop()
        self._stop_worker()
        if self.an is not None:
            try:
                self.an.stop_stream()
            except Exception:  # noqa: BLE001
                pass
        self.running = False
        self.btn.setText("  Avvia")
        self.btn.setIcon(icon("play", P.on_accent, 18))
        self.stat_lbl.setText("")

    def _reconfigure(self) -> None:
        if not self.running or self.an is None:
            return
        s = self._settings_obj()
        p = E.make_plan(s)
        self._stop_worker()
        try:
            self.syn.shutdown_stream()
            self.lo_err = self.an.set_rx(s, p)
            self.rx = StreamRx(trace_decim=p.trace_decim, decode=True)
            self.an.apply(p, self.rx.port, self.lo_err)
        except Exception as e:  # noqa: BLE001
            self._stop_all()
            self.statusBar().showMessage("Errore: %s" % e)
            QMessageBox.warning(self, APP_NAME, "Configurazione non applicata:\n%s" % e)
            return
        self.plan = p
        self.last_db = None
        self._auto_y = True
        self.plot.setXRange(s.center_hz - p.span_hz / 2, s.center_hz + p.span_hz / 2, padding=0)
        self.worker = TraceWorker(self.rx)
        self.worker.trace.connect(self._on_trace)
        self.worker.stats.connect(self._on_stats)
        self.worker.start()
        self.statusBar().showMessage("In acquisizione: %s, RBW %s" % (E.fmt_hz(s.center_hz), E.fmt_hz(p.rbw)))

    def on_restart_trace(self) -> None:
        if self.an is not None and self.plan is not None and self.running:
            try:
                self.an.restart_trace(self.plan)
            except Exception as e:  # noqa: BLE001
                self.statusBar().showMessage("Errore: %s" % e)

    def _on_trace(self, raw, blk: int, n: int) -> None:
        p = self.plan
        if p is None or len(raw) != p.n:
            return
        db = E.trace_dbfs(p, raw)
        f = p.freqs()
        m = np.abs(f - p.center_hz) <= p.span_hz / 2
        self.last_f, self.last_db = f[m], db[m]
        self.curve.setData(self.last_f, self.last_db)
        if self._auto_y and len(self.last_db):
            self._auto_y = False
            self.on_auto_y()
        self._draw_marker()

    def on_auto_y(self) -> None:
        """Riferimento e scala tali che rumore e picco stiano entrambi nelle 10 divisioni."""
        if self.last_db is None or not len(self.last_db):
            self._auto_y = True                 # alla prossima traccia
            return
        floor = float(np.percentile(self.last_db, 20))
        peak = float(np.max(self.last_db))
        need = (peak - floor) + 20              # 5 dB sopra il picco, 15 sotto il rumore
        k = next((i for i, d in enumerate(DIV_CHOICES) if 10 * d >= need), len(DIV_CHOICES) - 1)
        d = DIV_CHOICES[k]
        ref = d * np.ceil((peak + 5) / d)
        if ref - 10 * d > floor - 10:           # rumore troppo in basso: allarga
            k = min(k + 1, len(DIV_CHOICES) - 1)
            d = DIV_CHOICES[k]
            ref = d * np.ceil((peak + 5) / d)
        self._loading = True
        self.div.setCurrentIndex(k)
        self.ref.setValue(float(ref))
        self._loading = False
        self._yaxis()

    def _draw_marker(self) -> None:
        if not self.act_peak.isChecked() or self.last_db is None or not len(self.last_db):
            self.mk.setData([], [])
            self.marker_lbl.setText("")
            return
        i = int(np.argmax(self.last_db))
        self.mk.setData([self.last_f[i]], [self.last_db[i]])
        self.marker_lbl.setText("Picco  %s   %.2f dBFS" % (E.fmt_hz(self.last_f[i]), self.last_db[i]))

    def _on_stats(self, st: dict) -> None:
        if "error" in st:
            self.statusBar().showMessage("Errore di ricezione: %s" % st["error"])
            return
        self.stat_lbl.setText("%.1f tracce/s   datagrammi persi %d   tracce perse nel PL %d " %
                              (st["rate"], st["lost"], st["lost_pl"]))

    def on_save(self) -> None:
        if self.last_db is None:
            self.statusBar().showMessage("Nessuna traccia da salvare")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Salva traccia", "traccia.csv", "CSV (*.csv)")
        if not path:
            return
        p = self.plan
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["# LibreSDR", "centro Hz", p.center_hz, "span Hz", p.span_hz, "RBW Hz", round(p.rbw, 3),
                        "VBW Hz", round(p.vbw, 3), "rivelatore", E.TRACE_MODES[p.trace_mode]])
            w.writerow(["frequenza_Hz", "livello_dBFS"])
            for fv, dv in zip(self.last_f, self.last_db):
                w.writerow(["%.3f" % fv, "%.3f" % dv])
        self.statusBar().showMessage("Traccia salvata in %s" % path)

    # --- servizi per la pagina del sinottico -----------------------------------------------------------
    def stop_analyzer(self) -> None:
        if self.running:
            self._stop_all()
            self.statusBar().showMessage("Analizzatore fermato: la catena e' configurata dal sinottico")

    def warn(self, msg: str) -> None:
        QMessageBox.warning(self, APP_NAME, msg)

    def _tab_changed(self, i: int) -> None:
        if self.tabs.widget(i) is self.syn:
            self.syn.on_shown()
        else:
            self.syn.on_hidden()

    def closeEvent(self, e) -> None:  # noqa: N802
        self._save_settings()
        self.syn.shutdown()
        self._stop_all()
        if self.sdr is not None:
            self.sdr.close()
        super().closeEvent(e)


if __name__ == "__main__":
    sys.exit(run_app(MainWindow, APP_NAME, APP_VERSION))
