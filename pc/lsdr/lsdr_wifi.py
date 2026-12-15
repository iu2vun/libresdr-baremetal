"""Scanner 2,4 GHz TornadoSDR (WiFi / Bluetooth LE) - GUI Tornado HP 9845C.
Il LO salta a passi su 2400-2484 MHz; a ogni passo si leggono campioni dalla catena decimata (piano scan24, 15,36 MS/s)
e gli spettri si ricuciono in una sola spazzolata. Mostra spettro (istantaneo + max-hold), cascata, potenza e occupazione
dei canali WiFi 1-13 e livelli dei canali pubblicitari BLE 37/38/39. Nessuna decodifica dei pacchetti (SSID, indirizzi).

Uso:  py lsdr_wifi.py [--ip 192.168.50.2] [--sim] [--fast]      (--fast = piano scan24h a 7,68 MS/s, piu' leggero)
Tasti: F1-F8 softkey, F11 schermo intero."""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, QRectF, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget

import hp9845 as H
import rx_chain as RC
import scan24_core as SC
import tornado_brand as BR
from hp9845 import Key

APP = "TornadoSDR_Scanner24"
ROWS_WF = 120


def cfg_path() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / ".config") / APP / "settings.json"


def load_cfg() -> dict:
    try:
        return json.loads(cfg_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cfg(d: dict) -> None:
    try:
        cfg_path().parent.mkdir(parents=True, exist_ok=True)
        cfg_path().write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception:
        pass


def _wf_lut() -> np.ndarray:
    cols = [(0, 0, 0), (16, 16, 255), (0, 255, 255), (0, 255, 0), (255, 255, 0), (255, 255, 255)]
    lut = np.zeros((256, 3), np.uint8)
    for i in range(256):
        lut[i] = cols[min(len(cols) - 1, i * len(cols) // 256)]
    return lut


class Worker(QObject):
    sweep = Signal(object)
    msg = Signal(str, str)

    def __init__(self, scanner: SC.Scanner):
        super().__init__()
        self.sc = scanner
        self.pause = False
        self._run = False
        self._th = None

    def start(self):
        self._run = True
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def stop(self):
        self._run = False
        if self._th:
            self._th.join(timeout=3.0)

    def _loop(self):
        try:
            self.sc.configure()
        except Exception as e:  # noqa: BLE001
            self.msg.emit("ERRORE CONFIGURAZIONE: %s" % e, "err")
            return
        while self._run:
            if self.pause:
                time.sleep(0.05)
                continue
            try:
                self.sweep.emit(self.sc.sweep())
            except Exception as e:  # noqa: BLE001
                self.msg.emit("ERRORE SPAZZOLATA: %s" % e, "err")
                time.sleep(0.5)


class Main(QWidget):
    def __init__(self, src, label: str, cfg: dict, kind: str):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - SCANNER 2.4 GHZ TORNADOSDR")
        self.src, self.label, self.kind = src, label, kind
        self.ref = float(cfg.get("ref", -30.0))
        self.dwell = float(cfg.get("dwell", 0.02))
        self.margin = float(cfg.get("margin", 10.0))
        self.rxgain = cfg.get("rxgain", None)
        self.hold_on = bool(cfg.get("hold", True))
        self.state = SC.ScanState(margin_db=self.margin)
        self.res: dict | None = None
        self.sw = None
        self.csv = None
        self.csv_path = ""
        self._cb = None
        self._wf = None
        self._t0 = time.time()

        self.header = H.TextLines(1)
        self.pw = pg.PlotWidget(background="#000000")
        self.pwf = pg.PlotWidget(background="#000000")
        self.panel = H.TextLines(27)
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
        body.addWidget(self.panel, 3)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        lay.addWidget(self.header)
        lay.addLayout(body, 1)
        for w in (self.info, self.console, self.prompt, self.sep, self.keys, self.status):
            lay.addWidget(w)
        self._build_plots()
        self._build_menu()
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("F11"), self, activated=lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        crt = cfg.get("crt", {})
        self.crt = H.CrtOverlay(self, H.CrtSettings(**{k: v for k, v in crt.items() if k in H.CrtSettings.__dataclass_fields__}))

        self.scanner = SC.Scanner(src, kind=kind, dwell=self.dwell, log=lambda *a: self.log(" ".join(map(str, a))))
        self.worker = Worker(self.scanner)
        self.worker.sweep.connect(self._on_sweep)
        self.worker.msg.connect(self.log)
        self.prompt.set_hint("USA I SOFTKEY (F1-F8)")
        self.keys.set_keys(self.menu)
        self._tick()
        QTimer(self, interval=1000, timeout=self._tick).start()
        self.log("TORNADOSDR SCANNER 2.4 GHZ - %s - PIANO %s" % (label, kind.upper()), "info")
        self.log("0 DBFS = TONO COMPLESSO CON I E Q DI AMPIEZZA 2048; POTENZA CANALE = SOMMA DEI BIN", "info")

    # ---- grafici ----
    def _build_plots(self):
        pen_w = pg.mkPen("#FFFFFF")
        for pw in (self.pw, self.pwf):
            pw.setMenuEnabled(False)
            pw.hideButtons()
            for ax in ("left", "bottom"):
                a = pw.getAxis(ax)
                a.setPen(pen_w)
                a.setTextPen(pen_w)
            pw.showGrid(x=True, y=True, alpha=0.35)
            pw.getViewBox().setMouseEnabled(x=False, y=False)
        self.pw.setLabel("bottom", "MHZ")
        self.pw.setLabel("left", "DBFS")
        self.pw.setXRange(2400, 2484, padding=0)
        self.c_hold = self.pw.plot([], [], pen=pg.mkPen("#FF00FF", width=1))
        self.c_live = self.pw.plot([], [], pen=pg.mkPen("#FFFF00", width=1))
        self.labels = []
        for n, fc in SC.WIFI_CH.items():
            if n > 13:
                continue
            ln = pg.InfiniteLine(fc / 1e6, angle=90, pen=pg.mkPen("#1010FF", style=pg.QtCore.Qt.PenStyle.DashLine))
            self.pw.addItem(ln, ignoreBounds=True)
            t = pg.TextItem(str(n), color="#00FFFF", anchor=(0.5, 0))
            self.pw.addItem(t, ignoreBounds=True)
            self.labels.append((t, fc / 1e6))
        self.pwf.invertY(True)
        self.pwf.setYRange(0, ROWS_WF, padding=0)
        self.pwf.setXLink(self.pw)
        self.pwf.getAxis("left").setStyle(showValues=False)
        self.img = pg.ImageItem(axisOrder="row-major")
        self.img.setLookupTable(_wf_lut())
        self.pwf.addItem(self.img)
        self._set_ylim()

    def _set_ylim(self):
        self.pw.setYRange(self.ref - 90, self.ref, padding=0)
        for t, x in self.labels:
            t.setPos(x, self.ref)
        self.img.setLevels((self.ref - 80, self.ref))

    # ---- ciclo dati ----
    def start(self):
        try:
            if hasattr(self.src, "start"):
                self.src.start()
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE AVVIO SORGENTE: %s" % e, "err")
        self._apply_gain()
        self.worker.start()

    def closeEvent(self, ev):  # noqa: N802
        self.worker.stop()
        self._csv_close()
        try:
            self.src.close()
        except Exception:
            pass
        c = self.crt.cfg
        save_cfg(dict(ref=self.ref, dwell=self.dwell, margin=self.margin, rxgain=self.rxgain, hold=self.hold_on,
                      crt=dict(enabled=c.enabled, blur=c.blur, glow=c.glow, scan=c.scan, corner=c.corner)))
        super().closeEvent(ev)

    def _on_sweep(self, sw: SC.Sweep):
        self.sw = sw
        self.res = self.state.update(sw)
        x = sw.f / 1e6
        self.c_live.setData(x, sw.avg)
        if self.hold_on and self.state.maxhold is not None:
            self.c_hold.setData(x, self.state.maxhold)
        else:
            self.c_hold.setData([], [])
        if self._wf is None or self._wf.shape[1] != len(sw.avg):
            self._wf = np.full((ROWS_WF, len(sw.avg)), -140.0, np.float32)
            self.img.setRect(QRectF(sw.f[0] / 1e6, 0, (sw.f[-1] - sw.f[0]) / 1e6, ROWS_WF))
        self._wf = np.roll(self._wf, 1, axis=0)
        self._wf[0] = sw.avg
        self.img.setImage(self._wf, autoLevels=False, levels=(self.ref - 80, self.ref))
        self.img.setRect(QRectF(sw.f[0] / 1e6, 0, (sw.f[-1] - sw.f[0]) / 1e6, ROWS_WF))
        self._draw_panel()
        self._csv_row()

    def _draw_panel(self):
        v, r = self.panel, self.res
        v.set_line(0, [("SCANSIONE 2.4 GHZ  ", "white"), ("%d PASSI" % len(self.scanner.centers), "cyan")])
        v.set_line(2, [("CANALI WIFI 20 MHZ", "white")])
        v.set_line(3, [("CH  MHZ    DBFS   OCCUPAZIONE", "!white")])
        if not r:
            return
        for k, n in enumerate(range(1, 14)):
            c = r["chans"][n]
            occ = c["occ"]
            nb = int(round(occ * 12))
            col = "green" if occ < 0.3 else "yellow" if occ < 0.6 else "red"
            v.set_line(4 + k, [("%2d  %4d  " % (n, round(c["fc"] / 1e6)), "white"), ("%6.1f  " % c["power"], "cyan"),
                               ("#" * nb, col), ("." * (12 - nb), "blue"), (" %3d%%" % round(occ * 100), col)])
        v.set_line(18, [])
        v.set_line(19, [("BLUETOOTH LE - CANALI PUBBLICITARI", "white")])
        for k, (c, f) in enumerate(SC.BLE_ADV.items()):
            lv = r["ble"][c]
            act = lv > r["floor"] + 12
            v.set_line(20 + k, [("%d  %4d MHZ  " % (c, round(f / 1e6)), "white"), ("%6.1f DBFS  " % lv, "cyan"),
                                ("ATTIVO" if act else "-", "green" if act else "blue")])
        v.set_line(23, [])
        v.set_line(24, [("FONDO ", "white"), ("%.1f DBFS" % r["floor"], "yellow")])
        v.set_line(25, [("SPAZZOLATA ", "white"), ("%.2f S" % self.sw.dt, "yellow"), ("   N. %d" % self.state.nsweeps, "cyan"),
                        ("   PERSI %d" % self.sw.lost, "red" if self.sw.lost else "white")])

    # ---- registrazione CSV ----
    def _csv_row(self):
        if not self.csv or not self.res:
            return
        r = self.res
        self.csv.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3], "%.1f" % r["floor"]]
                          + ["%.1f" % r["chans"][n]["power"] for n in range(1, 14)]
                          + ["%.2f" % r["chans"][n]["occ"] for n in range(1, 14)]
                          + ["%.1f" % r["ble"][c] for c in (37, 38, 39)])

    def _csv_close(self):
        if self.csv:
            self._fh.close()
            self.csv = None

    def _rec(self):
        if self.csv:
            self._csv_close()
            self.log("REGISTRAZIONE CHIUSA: %s" % self.csv_path, "ok")
            return
        d = Path.home() / "Documents" / "TornadoSDR"
        d.mkdir(parents=True, exist_ok=True)
        self.csv_path = str(d / datetime.now().strftime("scan24_%Y%m%d_%H%M%S.csv"))
        self._fh = open(self.csv_path, "w", newline="", encoding="utf-8")
        self.csv = csv.writer(self._fh)
        self.csv.writerow(["utc", "fondo_dbfs"] + ["ch%d_dbfs" % n for n in range(1, 14)] + ["ch%d_occ" % n for n in range(1, 14)]
                          + ["ble37_dbfs", "ble38_dbfs", "ble39_dbfs"])
        self.log("REGISTRAZIONE CSV: %s" % self.csv_path, "ok")

    def _save_spectrum(self):
        if self.sw is None:
            return
        d = Path.home() / "Documents" / "TornadoSDR"
        d.mkdir(parents=True, exist_ok=True)
        p = d / datetime.now().strftime("spettro24_%Y%m%d_%H%M%S.csv")
        mh = self.state.maxhold if self.state.maxhold is not None else self.sw.peak
        with open(p, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["f_hz", "medio_dbfs", "picco_dbfs", "maxhold_dbfs"])
            for i in range(len(self.sw.f)):
                w.writerow(["%.0f" % self.sw.f[i], "%.1f" % self.sw.avg[i], "%.1f" % self.sw.peak[i], "%.1f" % mh[i]])
        self.log("SPETTRO SALVATO: %s" % p, "ok")

    # ---- comandi ----
    def _apply_gain(self):
        try:
            self.src.set_gain(self.rxgain is None, int(self.rxgain or 0))
            self.log("GUADAGNO RX: " + ("AGC HARDWARE" if self.rxgain is None else "%d DB MANUALE" % self.rxgain))
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE GUADAGNO RX: %s" % e, "err")

    def _build_menu(self):
        def ask_dwell(s):
            self.dwell = max(0.005, min(0.5, float(s.replace(",", ".")) / 1e3))
            self.scanner.dwell = self.dwell
            self.log("PERMANENZA %.0f MS PER PASSO" % (self.dwell * 1e3))

        def ask_ref(s):
            self.ref = float(s.replace(",", "."))
            self._set_ylim()

        def ask_gain(s):
            s = s.strip().lower()
            self.rxgain = None if s in ("a", "agc", "auto") else max(0, min(73, int(float(s.replace(",", ".")))))
            self._apply_gain()

        def ask_margin(s):
            self.margin = max(3.0, min(40.0, float(s.replace(",", "."))))
            self.state.margin_db = self.margin
            self.log("SOGLIA OCCUPAZIONE: FONDO + %.0f DB" % self.margin)

        def hold():
            self.hold_on = not self.hold_on

        def reset():
            self.state.reset_hold()
            self.state.occ = {n: 0.0 for n in SC.WIFI_CH}
            self.log("MAX-HOLD E OCCUPAZIONE AZZERATI")

        def pause():
            self.worker.pause = not self.worker.pause

        self.menu = [
            Key(lambda: "PERM %.0f MS" % (self.dwell * 1e3), lambda: self._ask("PERMANENZA MS (5-500)", "%.0f" % (self.dwell * 1e3), ask_dwell)),
            Key(lambda: "RIF %+.0f" % self.ref, lambda: self._ask("LIVELLO DI RIFERIMENTO DBFS", "%.0f" % self.ref, ask_ref)),
            Key(lambda: "GUAD " + ("AGC" if self.rxgain is None else "%d" % self.rxgain),
                lambda: self._ask("GUADAGNO RX DB 0-73 (A = AGC HW)", "A" if self.rxgain is None else "%d" % self.rxgain, ask_gain)),
            Key("MAX HOLD", hold, lambda: self.hold_on),
            Key("AZZERA", reset),
            Key("PAUSA", pause, lambda: self.worker.pause),
            Key("REGISTRA", self._rec, lambda: self.csv is not None),
            Key(lambda: "SOGLIA +%.0f" % self.margin, lambda: self._ask("SOGLIA OCCUPAZIONE DB SUL FONDO", "%.0f" % self.margin, ask_margin)),
        ]
        self.menu2 = [Key("SALVA SPETTRO", self._save_spectrum)]

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == pg.QtCore.Qt.Key.Key_S and not self.prompt.active:
            self._save_spectrum()
        else:
            super().keyPressEvent(e)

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

    def _key(self, i: int):
        if self.prompt.active:
            self.prompt.end()
            self._cb = None
        self.keys.trigger(i)

    def log(self, text: str, kind: str = "info"):
        self.console.log(text, kind)

    def _tick(self):
        t = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  SCANNER 2.4 GHZ TORNADOSDR  ", "white"),
                                 ("PL 0.6 / FW 0.19   ", "cyan"), ("UTC %s" % t, "yellow")])
        self.info.set_line(0, [("BANDA ", "white"), ("2400-2484 MHZ", "yellow"), ("  PIANO ", "white"),
                               ("%s %.2f MS/S" % (self.kind.upper(), self.scanner.plan.fs_out / 1e6), "green"),
                               ("  BIN %.1f KHZ" % (self.scanner.df / 1e3), "white")])
        self.info.set_line(1, [("RIF %+.0f DBFS  PERMANENZA %.0f MS  SOGLIA FONDO+%.0f DB" % (self.ref, self.dwell * 1e3, self.margin), "cyan")])
        self.status.set_line(0, [(self.label + "  ", "white"), ("PAUSA  " if self.worker.pause else "", "yellow"),
                                 ("REC CSV  " if self.csv else "", "red"), ("S = SALVA SPETTRO", "cyan")])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Scanner 2,4 GHz TornadoSDR (Tornado HP 9845C)")
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--fast", action="store_true", help="piano scan24h (7,68 MS/s, piu' leggero per il PC)")
    ap.add_argument("--grab", default="")
    ap.add_argument("--wait", type=float, default=8.0)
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
    kind = "scan24h" if args.fast else "scan24"
    cfg = {} if args.grab else load_cfg()
    if args.sim:
        import scan24_sim
        src, label = scan24_sim.build_sim(kind), "SIMULATA"
    else:
        try:
            src, label = RC.connect_board(args.ip, log=print), args.ip
        except Exception as e:  # noqa: BLE001
            print("Scheda non raggiungibile (%s): %s\nUso --sim per provare senza scheda." % (args.ip, e))
            return 2
    if splash:
        splash.run_to(0.5, 0.6)
    w = Main(src, label, cfg, kind)
    w.setWindowIcon(BR.app_icon())
    if args.grab:
        w.resize(1400, 860)
        w.show()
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
