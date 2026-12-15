"""Pannello FIR TornadoSDR (PL 0.6): progetto, anteprima della risposta, applicazione sulla scheda. Stile HP 9845C.
Si apre da lsdr_sa.py (SISTEMA -> FIR) oppure da solo:  py fir_panel.py [--sim] [--ip 192.168.50.2]
Il pannello scrive solo i 64 coefficienti (e da' APPLY): i registri del CIC (R, scorrimento, guadagno) e CTRL
restano quelli impostati; R qui serve al modello (risposta della catena) e deve coincidere con quello della scheda."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFileDialog, QVBoxLayout, QWidget

import fir_design as FD
import hp9845 as H
import sa_core as S
from hp9845 import COL, Key

YMAX, YMIN, NDY, NDX = 10.0, -110.0, 12, 10


def _cycle(seq, cur):
    seq = list(seq)
    return seq[(seq.index(cur) + 1) % len(seq)] if cur in seq else seq[0]


class FirModel:
    """Parametri + coefficienti + analisi, senza grafica (collaudabile)."""

    def __init__(self, fs_in: float = 30.72e6):
        self.fs_in, self.R = float(fs_in), 1
        fs = self.fs_fir
        self.fpass, self.fstop = 0.18 * fs, 0.30 * fs
        self.method, self.att, self.ripple, self.droop, self.hb, self.gain_db = "remez", 80.0, 0.1, True, True, 0.0
        self.hq = None
        self.ana: dict = {}
        self.origin = "-"

    @property
    def fs_fir(self) -> float:
        return self.fs_in / self.R

    def params(self) -> dict:
        return dict(fs_in=self.fs_in, R=self.R, fpass=self.fpass, fstop=self.fstop, method=self.method, att=self.att,
                    ripple=self.ripple, droop=self.droop, hb=self.hb, gain_db=self.gain_db)

    def set_params(self, d: dict):
        for k in ("fs_in", "fpass", "fstop", "att", "ripple", "gain_db"):
            if k in d:
                setattr(self, k, float(d[k]))
        for k in ("R",):
            if k in d:
                self.R = int(d[k])
        for k in ("method",):
            if k in d:
                self.method = str(d[k])
        for k in ("droop", "hb"):
            if k in d:
                setattr(self, k, bool(d[k]))

    def design(self):
        hu, _ = FD.design(self.fs_in, self.R, self.fpass, self.fstop, self.method, self.att, self.ripple, self.droop)
        self.hq = FD.quantize(hu, self.gain_db)
        self.origin = "PROGETTATI"
        self.analyze()

    def set_hq(self, hq, origin: str):
        self.hq = np.asarray(hq, dtype=np.int64)
        self.origin = origin
        self.analyze()

    def analyze(self):
        self.ana = FD.analyze(self.hq, self.fs_in, self.R, self.fpass, self.fstop, self.hb)

    def response(self, n: int = 1500):
        fs = self.fs_fir
        f = np.linspace(0.0, fs / 2.0, n)
        fir = FD.db(np.abs(FD.fir_amp(self.hq, f, fs)))
        cic = FD.db(np.abs(FD.cic_mag(f, self.fs_in, self.R)))
        hb = FD.db(np.abs(FD.hb_amp(f, fs))) if self.hb else np.zeros(n)
        c = lambda v: np.clip(np.asarray(v, dtype=float), -140.0, 60.0)  # noqa: E731
        return f, c(fir), c(cic), c(hb), c(fir + cic + hb)


class FirWindow(QWidget):
    def __init__(self, src, label: str = ""):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - FILTRO FIR TORNADOSDR")
        self.src, self.label = src, label
        self.m = FirModel(getattr(src, "fs", 30.72e6))
        self._cb = None
        self.header, self.pw = H.TextLines(1), pg.PlotWidget(background="#000000")
        self.info, self.console = H.TextLines(3), H.ConsoleView(4)
        self.prompt, self.sep, self.keys, self.status = H.PromptLine(), H.Separator(), H.SoftKeyBar(), H.TextLines(1)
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
        QShortcut(QKeySequence("F11"), self, activated=lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        self.crt = H.CrtOverlay(self, H.CrtSettings())
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  FILTRO FIR 127 PRESE  ", "white"), ("PL 0.6 / FW 0.19", "cyan")])
        self.prompt.set_hint("USA I SOFTKEY (F1-F8)")
        self._goto("main")
        self.redesign(first=True)
        self.setFocus()

    # ---- grafico ----
    def _build_plot(self):
        pi = self.pw.getPlotItem()
        for a in ("left", "bottom", "top", "right"):
            pi.hideAxis(a)
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.layout.setContentsMargins(0, 0, 0, 0)
        self.vb = pi.getViewBox()
        self.vb.setMouseEnabled(False, False)
        self.vb.setBorder(pg.mkPen("#FFFFFF"))
        self.vb.disableAutoRange()
        self.grid = pg.PlotDataItem(pen=pg.mkPen(COL["blue"], style=Qt.PenStyle.DotLine), connect="pairs")
        self.c_cic = pg.PlotDataItem(pen=pg.mkPen(COL["cyan"], width=1))
        self.c_hb = pg.PlotDataItem(pen=pg.mkPen(COL["magenta"], width=1))
        self.c_tot = pg.PlotDataItem(pen=pg.mkPen(COL["green"], width=1.5))
        self.c_fir = pg.PlotDataItem(pen=pg.mkPen(COL["yellow"], width=1.5))
        self.l_pass = pg.InfiniteLine(angle=90, pen=pg.mkPen(COL["white"], style=Qt.PenStyle.DashLine))
        self.l_stop = pg.InfiniteLine(angle=90, pen=pg.mkPen(COL["red"], style=Qt.PenStyle.DashLine))
        for it in (self.grid, self.c_cic, self.c_hb, self.c_tot, self.c_fir, self.l_pass, self.l_stop):
            self.vb.addItem(it)
        self.labels: list = []
        self.pw.setCursor(Qt.CursorShape.CrossCursor)

    def _redraw_axes(self, fmax_mhz: float):
        self.vb.setRange(xRange=(0, fmax_mhz), yRange=(YMIN, YMAX), padding=0)
        gx, gy = [], []
        for i in range(1, NDX):
            x = fmax_mhz * i / NDX
            gx += [x, x]
            gy += [YMIN, YMAX]
        for j in range(1, NDY):
            y = YMAX - j * (YMAX - YMIN) / NDY
            gx += [0, fmax_mhz]
            gy += [y, y]
        self.grid.setData(np.array(gx), np.array(gy))
        for t in self.labels:
            self.vb.removeItem(t)
        self.labels = []
        f = H.screen_font(14)
        for j in range(NDY + 1):
            y = YMAX - j * (YMAX - YMIN) / NDY
            t = pg.TextItem("%g" % y, color=COL["white"], anchor=(0, 0 if j == 0 else 1 if j == NDY else 0.5))
            t.setFont(f)
            t.setPos(0, y)
            self.vb.addItem(t)
            self.labels.append(t)
        for i in (0, 5, 10):
            t = pg.TextItem("%g MHz" % (fmax_mhz * i / NDX), color=COL["cyan"],
                            anchor=(0 if i == 0 else 1 if i == 10 else 0.5, 1))
            t.setFont(f)
            t.setPos(fmax_mhz * (0.06 if i == 0 else i / NDX), YMIN)
            self.vb.addItem(t)
            self.labels.append(t)

    # ---- ricalcolo e testo ----
    def log(self, text, kind="info"):
        self.console.log(text, kind)

    def redesign(self, first=False):
        try:
            self.m.design()
        except Exception as e:  # noqa: BLE001
            self.log("PROGETTO NON RIUSCITO: %s" % e, "err")
            if self.m.hq is None:
                return
        self.refresh()
        if not first:
            self.log("PROGETTATO (%s, R=%d)" % (self.m.method.upper(), self.m.R), "ok")

    def refresh(self):
        m = self.m
        if m.hq is None:
            return
        f, fir, cic, hb, tot = m.response()
        x = f / 1e6
        self._redraw_axes(float(x[-1]))
        self.c_fir.setData(x, fir)
        self.c_cic.setData(x, cic)
        self.c_hb.setData(x, hb if m.hb else [])
        self.c_tot.setData(x, tot)
        self.l_pass.setValue(m.fpass / 1e6)
        self.l_stop.setValue(m.fstop / 1e6)
        a = m.ana
        self.info.set_line(0, [("FS IN ", "white"), ("%.4f MS/S" % (m.fs_in / 1e6), "yellow"), ("  R ", "white"),
                               ("%d" % m.R, "yellow"), ("  FS FIR ", "white"), ("%.4f MS/S" % (m.fs_fir / 1e6), "yellow"),
                               ("  FPASS ", "white"), ("%.4f MHZ" % (m.fpass / 1e6), "yellow"), ("  FSTOP ", "white"),
                               ("%.4f MHZ" % (m.fstop / 1e6), "red"), ("  %s" % m.method.upper(), "cyan"),
                               ("  SEMIBANDA " + ("ON" if m.hb else "OFF"), "cyan"),
                               ("  DROOP " + ("ON" if m.droop else "OFF"), "cyan")])
        self.info.set_line(1, [("GUAD DC ", "white"), ("%.3f DB" % a["dc_gain_db"], "yellow"), ("  ONDUL FIR ", "white"),
                               ("%.3f DB" % a["fir_pass_ripple_db"], "yellow"), ("  ONDUL CATENA ", "white"),
                               ("%.2f DB" % a["chain_pass_ripple_db"], "yellow"), ("  ATT BANDA OSCURA ", "white"),
                               ("%.1f DB" % a["fir_stop_att_db"], "yellow"), ("  SOMMA|H| ", "white"),
                               ("%.2f" % a["l1_gain"], "yellow")])
        warn = []
        if m.hb and not a["hb_in_band"]:
            warn.append(("  FPASS > 0,2 FS FIR: LIMITE DEL SEMIBANDA", "red"))
        warn.append(("  SATURAZIONE POSSIBILE" if a["saturation_possible"] else "  SATURAZIONE IMPOSSIBILE",
                     "red" if a["saturation_possible"] else "green"))
        self.info.set_line(2, [("COEFFICIENTI ", "white"), (m.origin, "cyan")] + warn)
        self.status.set_line(0, [(" SORGENTE ", "white"), (self.label or "-", "cyan"),
                                 ("   GIALLO FIR  VERDE CATENA  CIANO CIC  MAGENTA SEMIBANDA", "white")])

    # ---- immissione ----
    def _ask(self, label, cb):
        self._cb = cb
        self.prompt.begin(label, "")

    def _accepted(self, text):
        cb, self._cb = self._cb, None
        self.setFocus()
        if cb and text.strip():
            try:
                cb(text)
            except (ValueError, KeyError) as e:
                self.log("VALORE NON VALIDO: %s" % e, "err")

    def _cancelled(self):
        self._cb = None
        self.setFocus()

    def _key(self, i):
        if self.prompt.active:
            self.prompt.end()
            self._cb = None
        self.keys.trigger(i)

    def _goto(self, name):
        self.keys.set_keys(self.menus[name])

    def _setp(self, **kw):
        old = self.m.params()
        self.m.set_params(kw)
        try:
            self.m.design()
        except Exception as e:  # noqa: BLE001
            self.m.set_params(old)
            self.log("RIFIUTATO: %s" % e, "err")
            return
        self.refresh()

    # ---- scheda ----
    def _sdr(self):
        sdr = getattr(self.src, "sdr", None)
        if sdr is None:
            self.log("SORGENTE SIMULATA: NIENTE SCHEDA", "warn")
        return sdr

    def _board(self, fn, *a):
        return self.src._c(fn, *a) if hasattr(self.src, "_c") else fn(*a)

    def board_read(self):
        sdr = self._sdr()
        if sdr is None:
            return
        try:
            hq = self._board(FD.load_from_board, sdr)
            self.m.set_hq(hq, "LETTI DALLA SCHEDA")
            self.refresh()
            self.log("COEFFICIENTI LETTI DALLA SCHEDA", "ok")
        except Exception as e:  # noqa: BLE001
            self.log("LETTURA FALLITA: %s" % e, "err")

    def board_write(self, apply: bool):
        sdr = self._sdr()
        if sdr is None or self.m.hq is None:
            return
        try:
            st = self._board(FD.apply_to_board, sdr, self.m.hq, apply)
            self.log("SCRITTI E VERIFICATI 64 COEFFICIENTI" + (" - APPLY ESEGUITO" if apply else " (SENZA APPLY)"), "ok")
            if apply:
                sat = [n for n, k in (("CIC", "sat_cic"), ("FIR", "sat_fir"), ("SEMIBANDA", "sat_semibanda")) if st.get(k)]
                self.log("STATUS 0x%X  %s  %s" % (st["status"], "IN FUNZIONE" if st["in_funzione"] else "CATENA NON ABILITATA (CTRL[0]=0)",
                                                  ("SATURAZIONE: " + ", ".join(sat)) if sat else "NESSUNA SATURAZIONE"),
                         "err" if sat else "info")
                if hasattr(self.src, "flush"):
                    self.src.flush(0.3)
        except Exception as e:  # noqa: BLE001
            self.log("SCHEDA: %s" % e, "err")

    def board_status(self):
        sdr = self._sdr()
        if sdr is None:
            return
        try:
            s = self._board(sdr.rd, FD.REG_STATUS)
            c = self._board(sdr.rd, FD.REG_CTRL)
            self.log("STATUS 0x%X: %s%s  SAT CIC=%d FIR=%d SB=%d   CTRL 0x%X" % (
                s, "IN FUNZIONE" if s & 1 else "FERMA", ", APPLY IN CORSO" if s & 2 else "",
                bool(s & 4), bool(s & 8), bool(s & 16), c), "info")
        except Exception as e:  # noqa: BLE001
            self.log("SCHEDA: %s" % e, "err")

    # ---- file ----
    def _dir(self):
        return str(Path.home() / "Documents")

    def file_save(self):
        name = "fir_%s.json" % datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(self, "SALVA FIR", str(Path(self._dir()) / name), "JSON (*.json)")
        if path:
            FD.save_json(path, self.m.hq, self.m.params())
            self.log("SALVATO %s" % path, "ok")

    def file_load(self):
        path, _ = QFileDialog.getOpenFileName(self, "CARICA FIR", self._dir(), "JSON (*.json)")
        if not path:
            return
        try:
            hq, meta = FD.load_json(path)
            if meta:
                self.m.set_params({k: v for k, v in meta.items() if k in self.m.params()})
            self.m.set_hq(hq, "DA FILE")
            self.refresh()
            self.log("CARICATO %s" % path, "ok")
        except Exception as e:  # noqa: BLE001
            self.log("CARICAMENTO FALLITO: %s" % e, "err")

    def report_save(self):
        name = "fir_report_%s.txt" % datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QFileDialog.getSaveFileName(self, "SALVA REPORT", str(Path(self._dir()) / name), "Testo (*.txt)")
        if path:
            m = self.m
            Path(path).write_text(FD.report(m.hq, m.fs_in, m.R, m.fpass, m.fstop, m.hb), encoding="utf-8")
            self.log("SALVATO %s" % path, "ok")

    # ---- menu ----
    def _build_menus(self):
        m = self.m
        back = Key("INDIETRO", lambda: self._goto("main"))
        go = lambda n: (lambda: self._goto(n))  # noqa: E731
        mhz = lambda s: S.parse_freq(s, 1e6)  # noqa: E731

        def ask_rate(s):
            v = mhz(s)
            self._setp(fs_in=v, fpass=min(m.fpass, 0.4 * v / m.R), fstop=min(m.fstop, 0.49 * v / m.R))

        def ask_r(s):
            r = int(float(s))
            self._setp(R=r, fpass=min(m.fpass, 0.4 * m.fs_in / r), fstop=min(m.fstop, 0.49 * m.fs_in / r))

        self.menus = {
            "main": [Key("PARAMETRI", go("par")), Key("METODO", go("met")), Key("SCHEDA", go("sch")), Key("FILE", go("file")),
                     Key(), Key(), Key(), Key("CHIUDI", self.hide)],
            "par": [Key("FS IN", lambda: self._ask("FS IN MHZ", ask_rate)), Key("R CIC", lambda: self._ask("R", ask_r)),
                    Key("FPASS", lambda: self._ask("FPASS MHZ", lambda s: self._setp(fpass=mhz(s)))),
                    Key("FSTOP", lambda: self._ask("FSTOP MHZ", lambda s: self._setp(fstop=mhz(s)))),
                    Key("ATT DB", lambda: self._ask("ATTENUAZIONE DB", lambda s: self._setp(att=S.parse_db(s)))),
                    Key("ONDUL DB", lambda: self._ask("ONDULAZIONE DB", lambda s: self._setp(ripple=S.parse_db(s)))),
                    Key("GUADAGNO", lambda: self._ask("GUADAGNO DB", lambda s: self._setp(gain_db=S.parse_db(s)))), back],
            "met": [Key("REMEZ", lambda: self._setp(method="remez"), lambda: m.method == "remez"),
                    Key("MIN QUADRATI", lambda: self._setp(method="firls"), lambda: m.method == "firls"),
                    Key("KAISER", lambda: self._setp(method="kaiser"), lambda: m.method == "kaiser"),
                    Key("DROOP CIC", lambda: self._setp(droop=not m.droop), lambda: m.droop),
                    Key("SEMIBANDA", lambda: self._setp(hb=not m.hb), lambda: m.hb), Key(), Key(), back],
            "sch": [Key("LEGGI", self.board_read), Key("APPLICA", lambda: self.board_write(True)),
                    Key("SOLO SCRIVI", lambda: self.board_write(False)), Key("STATO", self.board_status),
                    Key(), Key(), Key(), back],
            "file": [Key("SALVA JSON", self.file_save), Key("CARICA JSON", self.file_load),
                     Key("SALVA REPORT", self.report_save), Key(), Key(), Key(), Key(), back],
        }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--grab", default="")
    ap.add_argument("--menu", default="main")
    a = ap.parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    H.apply_hp_theme(app)
    pg.setConfigOptions(antialias=False, background="k", foreground="w")
    if a.sim:
        src, label = S.SimSource(), "SIMULATA"
    else:
        src, label = S.BoardSource.connect(a.ip, S.DEFAULT_FS, log=print), a.ip
    w = FirWindow(src, label)
    if a.grab:
        w.resize(1280, 800)
        w.show()
        w._goto(a.menu)

        def fin():
            w.grab().save(a.grab)
            print("schermata salvata:", a.grab)
            app.quit()
        QTimer.singleShot(1500, fin)
    else:
        w.showMaximized()
    rc = app.exec()
    try:
        src.close()
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
