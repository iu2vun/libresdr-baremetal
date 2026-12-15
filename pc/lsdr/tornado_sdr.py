"""TornadoSDR - applicazione unica (Tornado HP 9845C): ricevitore, analizzatore di spettro, scanner WiFi/BLE 2,4 GHz,
filtro FIR, sinottico della catena RX e trasmettitore in un solo programma, con splash e intestazione TORNADO LABORATORI.

Si apre sul menu principale (softkey F1-F8); ogni modulo e' lo stesso programma che si lancia anche da solo
(lsdr_rx.py, lsdr_sa.py, lsdr_wifi.py, fir_panel.py, lsdr_syn.py, lsdr_tx.py), incorporato nella finestra. Alla volta e' attivo un solo
modulo, con la sua connessione alla scheda: tornando al menu (F12 in qualunque modulo) la connessione viene chiusa e
l'acquisizione si ferma.

Uso:  py tornado_sdr.py [--ip 192.168.50.2] [--sim] [--fast] [--open rx|sa|wifi|fir|syn|tx]
      --fast = scanner WiFi con il piano scan24h (7,68 MS/s, piu' leggero per il PC)
Tasti: F1-F8 softkey, F9 = pannello RF della scheda (banda, guadagno, AGC), F12 = ritorno al menu TornadoSDR,
      F11 schermo intero, Esc = menu del modulo.
Il TX e' spento all'apertura e si spegne (con attenuazione al massimo) quando si esce dal modulo."""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import pyqtgraph as pg
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget

import hp9845 as H
import rf_panel as RFP
import tornado_brand as BR
from hp9845 import Key

APP_VERSION = "1.0.0"
VERSION = "PL 0.6 / FW 0.19"
IP_DEFAULT = "192.168.50.2"

MODULES = (
    ("rx", "RICEVITORE", "AM FM SSB CW, MODULAZIONI DIGITALI, ADS-B 1090, 433 MHZ, RDS, REGISTRAZIONE"),
    ("sa", "ANALIZZATORE", "ANALIZZATORE DI SPETTRO FINO A 30,72 MS/S: RBW, RIVELATORI, MARCATORI, CSV"),
    ("wifi", "WIFI / BLE", "SCANNER 2,4 GHZ: CANALI WIFI 1-13 E CANALI PUBBLICITARI BLE 37/38/39"),
    ("fir", "FILTRO FIR", "PROGETTO E CARICAMENTO DEL FIR A 127 PRESE, RISPOSTA DELLA CATENA"),
    ("syn", "SINOTTICO", "SCHEMA DELLA CATENA RX (ADC, CIC, FIR, SEMIBANDA, FLUSSO) CON I REGISTRI"),
    ("tx", "TRASMETTITORE", "TX DA DDR: PORTANTE, AM, FM, SSB, OOK, FSK, PSK, FILE I/Q; SINOTTICO TX"),
)


class Host(QWidget):
    def __init__(self, ip: str, sim: bool, fast: bool):
        super().__init__()
        self.ip, self.sim, self.fast = ip, sim, fast
        self.setWindowTitle("TORNADO LABORATORI - TORNADOSDR %s" % APP_VERSION)
        self.cur: QWidget | None = None
        self.cur_name = ""
        self.srcs: list = []
        self.box: QWidget | None = None
        self.rf = RFP.RfPage(self._rf_close)

        self.stack = QStackedWidget()
        self.home = QWidget()
        self.header = H.TextLines(1)
        self.body = H.TextLines(16)
        self.console = H.ConsoleView(4)
        self.sep = H.Separator()
        self.keys = H.SoftKeyBar()
        self.status = H.TextLines(1)

        logo = QLabel()
        logo.setPixmap(BR.logo_pixmap(260))
        logo.setAlignment(Qt.AlignCenter)
        row = QHBoxLayout()
        row.addWidget(logo, 0)
        row.addWidget(self.body, 1)
        hl = QVBoxLayout(self.home)
        hl.setContentsMargins(6, 4, 6, 4)
        hl.setSpacing(2)
        hl.addWidget(self.header)
        hl.addLayout(row, 1)
        for w in (self.console, self.sep, self.keys, self.status):
            hl.addWidget(w)
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.rf)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

        keys = [Key(label, (lambda n=n: self.open(n))) for n, label, _ in MODULES]
        keys += [Key()] * (7 - len(keys))
        keys.append(Key("ESCI", self.close))
        self.keys.set_keys(keys)
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self.home, activated=lambda i=i: self.keys.trigger(i))
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_full)
        QShortcut(QKeySequence("F9"), self, activated=self._rf_toggle)
        QShortcut(QKeySequence("F12"), self, activated=self.back)

        self.crt = H.CrtOverlay(self, H.CrtSettings())
        self._board = "SIMULATA" if sim else "..."
        self._draw()
        QTimer(self, interval=1000, timeout=self._draw).start()
        self.log("TORNADOSDR %s - SCHEDA %s" % (VERSION, "SIMULATA" if sim else ip), "info")
        self.log("SCEGLI UN MODULO CON F1-F6. NEI MODULI: F9 = RF SCHEDA, F12 = QUESTO MENU.", "info")
        if not sim:
            QTimer.singleShot(300, self._ping)

    # ---- menu principale ----
    def log(self, text: str, kind: str = "info"):
        self.console.log(text, kind)

    def _ping(self):
        try:
            from lsdr_net import LibreSDR
            s = LibreSDR(self.ip, timeout=0.3, retries=1)
            try:
                s.ping()
                self._board = "RAGGIUNGIBILE"
            finally:
                s.close()
        except Exception:  # noqa: BLE001
            self._board = "NON RISPONDE"
            self.log("LA SCHEDA %s NON RISPONDE: CONTROLLA CAVO, ALIMENTAZIONE E INDIRIZZO PC 192.168.50.10/24" % self.ip, "err")
        self._draw()

    def _draw(self):
        t = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  TORNADOSDR %s  " % APP_VERSION, "white"), ("%s   " % VERSION, "cyan"),
                                 ("UTC %s" % t, "yellow")])
        b = self.body
        for i in range(16):
            b.set_line(i, [])
        b.set_line(0, [("MENU PRINCIPALE", "yellow")])
        for k, (n, label, desc) in enumerate(MODULES):
            b.set_line(2 + 2 * k, [("F%d  " % (k + 1), "cyan"), ("%-12s" % label, "yellow")])
            b.set_line(3 + 2 * k, [("      " + desc, "white")])
        b.set_line(15, [("F8  ", "cyan"), ("ESCI", "white")])
        col = "green" if self._board in ("RAGGIUNGIBILE", "SIMULATA") else ("red" if self._board == "NON RISPONDE" else "white")
        self.status.set_line(0, [("SCHEDA ", "white"), (self._board, col), ("" if self.sim else "  %s" % self.ip, "cyan"),
                                 ("   F11 SCHERMO INTERO", "white")])

    def _toggle_full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    # ---- moduli ----
    def _build(self, name: str):
        """Crea la sorgente e il widget del modulo; restituisce (widget, avvia)."""
        ip, sim = self.ip, self.sim
        if name == "rx":
            import lsdr_rx as M
            import rx_chain as RC
            src, label = (M.build_sim(), "SIMULATA") if sim else (RC.connect_board(ip, log=print), ip)
            self.srcs.append(src)
            w = M.Main(src, label, M.load_cfg(), sim)
            return w, w.start
        if name == "sa":
            import lsdr_sa as M
            import sa_core as S
            cfg = M.load_cfg()
            params = S.Params.from_dict(cfg.get("params", {}))
            if params.rate not in S.RATES:
                params.rate = S.DEFAULT_FS
            params = params.clamped(params.rate)
            src, label = (S.SimSource(fs=params.rate), "SIMULATA") if sim else (S.BoardSource.connect(ip, params.rate, log=print), ip)
            self.srcs.append(src)
            w = M.Main(src, label, params, cfg)
            return w, w.start
        if name == "wifi":
            import lsdr_wifi as M
            import rx_chain as RC
            kind = "scan24h" if self.fast else "scan24"
            if sim:
                import scan24_sim
                src, label = scan24_sim.build_sim(kind), "SIMULATA"
            else:
                src, label = RC.connect_board(ip, log=print), ip
            self.srcs.append(src)
            w = M.Main(src, label, M.load_cfg(), kind)
            return w, w.start
        import sa_core as S
        src, label = (S.SimSource(), "SIMULATA") if sim else (S.BoardSource.connect(ip, S.DEFAULT_FS, log=print), ip)
        self.srcs.append(src)
        if name == "fir":
            import fir_panel as M
            return M.FirWindow(src, label), (lambda: None)
        if name == "tx":
            import lsdr_tx as M
            return M.TxWindow(src, label), (lambda: None)
        import lsdr_syn as M
        return M.SynWindow(src, label), (lambda: None)

    def open(self, name: str):
        if self.cur is not None:
            return
        label = next(l for n, l, _ in MODULES if n == name)
        self.log("APERTURA %s..." % label, "info")
        QApplication.processEvents()
        try:
            w, start = self._build(name)
        except Exception as e:  # noqa: BLE001
            self._release_sources()
            self.log("ERRORE %s: %s" % (label, e), "err")
            return
        self.cur, self.cur_name = w, name
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        hint = H.TextLines(1)
        hint.set_line(0, [(" F9 ", "!white"), (" RF SCHEDA (BANDA, GUADAGNO, AGC)   ", "white"), (" F12 ", "!white"),
                          (" MENU TORNADOSDR   ", "white"), (" F11 ", "!white"), (" SCHERMO INTERO", "white")])
        bl.addWidget(w, 1)
        bl.addWidget(hint)
        self.box = box
        self.rf.bind(name, w, self.srcs[-1] if self.srcs else None)
        self.stack.addWidget(box)
        self.stack.setCurrentWidget(box)
        self.setWindowTitle("TORNADO LABORATORI - TORNADOSDR - " + label)
        try:
            start()
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE AVVIO %s: %s" % (label, e), "err")
            self.back()
            return
        try:
            w.log("F9 = RF SCHEDA  F12 = MENU TORNADOSDR", "info")
        except Exception:  # noqa: BLE001
            pass
        w.setFocus()

    def _rf_toggle(self):
        if self.cur is None:
            return
        if self.stack.currentWidget() is self.rf:
            self._rf_close()
        else:
            self.rf.refresh()
            self.stack.setCurrentWidget(self.rf)
            self.rf.setFocus()

    def _rf_close(self):
        if self.box is not None:
            self.stack.setCurrentWidget(self.box)
            if self.cur is not None:
                self.cur.setFocus()

    def _release_sources(self):
        for s in self.srcs:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass
        self.srcs = []

    def back(self):
        w = self.cur
        if w is None:
            return
        self.cur = None
        try:
            w.close()                       # closeEvent: ferma l'acquisizione, salva le impostazioni
        except Exception as e:  # noqa: BLE001
            print("chiusura modulo:", e)
        self._release_sources()
        self.stack.setCurrentWidget(self.home)
        if self.box is not None:
            self.stack.removeWidget(self.box)
            self.box.deleteLater()          # elimina anche il modulo, figlio del contenitore
            self.box = None
        self.rf.name, self.rf.w, self.rf.src = "", None, None
        self.setWindowTitle("TORNADO LABORATORI - TORNADOSDR %s" % APP_VERSION)
        self.log("CHIUSO %s" % self.cur_name.upper(), "info")
        self.home.setFocus()

    def closeEvent(self, ev):  # noqa: N802
        if self.cur is not None:
            self.back()
        super().closeEvent(ev)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="TornadoSDR - applicazione unica (Tornado HP 9845C)")
    ap.add_argument("--ip", default=IP_DEFAULT)
    ap.add_argument("--sim", action="store_true", help="sorgente simulata, senza scheda")
    ap.add_argument("--fast", action="store_true", help="scanner WiFi piu' leggero (scan24h)")
    ap.add_argument("--open", default="", choices=[""] + [m[0] for m in MODULES], help="apre subito un modulo")
    ap.add_argument("--grab", default="", help="salva una schermata PNG ed esce (prova)")
    ap.add_argument("--wait", type=float, default=4.0)
    args = ap.parse_args(argv)

    sys.setswitchinterval(0.001)
    if sys.platform == "win32":                         # icona corretta nella barra delle applicazioni
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TornadoLaboratori.TornadoSDR")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication.instance() or QApplication(sys.argv[:1])
    H.apply_hp_theme(app)
    pg.setConfigOptions(antialias=False, background="k", foreground="w")
    app.setWindowIcon(BR.app_icon())
    splash = None
    if not args.grab:
        splash = BR.SplashScreen("1.0")
        splash.show()
        splash.set_progress(0.05)
        splash.run_to(0.7, 0.6)
    w = Host(args.ip, args.sim, args.fast)
    w.setWindowIcon(BR.app_icon())
    if splash:
        splash.run_to(1.0, 0.8)
        splash.close()
    if args.grab:
        w.resize(1400, 860)
        w.show()
        if args.open:
            w.open(args.open)

        def finish():
            w.grab().save(args.grab)
            print("schermata salvata:", args.grab)
            w.close()
            app.quit()

        QTimer.singleShot(int(args.wait * 1000), finish)
    else:
        w.showMaximized()
        if args.open:
            w.open(args.open)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
