"""Pannello RF della scheda (AD9363) per l'app unica TornadoSDR - GUI Tornado HP 9845C.

Si apre con F9 da qualunque modulo; lavora sulla stessa connessione del modulo attivo (comandi serializzati dal blocco
`_c` della sorgente), senza fermare l'acquisizione. Comandi: banda analogica del ricevitore (filtro RF 0,2-28 MHz), modo
di controllo del guadagno (manuale, AGC lento, rapido, ibrido), guadagno manuale 0-73 dB, lettura di RSSI e temperatura.
L'AD9363 non ha un preamplificatore commutabile: LNA, mixer e filtro sono nel guadagno 0-73 dB."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QVBoxLayout, QWidget

import hp9845 as H
from hp9845 import Key

MODES = ((0, "MANUALE"), (2, "AGC LENTO"), (1, "AGC RAPIDO"), (3, "AGC IBRIDO"))
BW_PRESETS = (0.2e6, 0.5e6, 1e6, 2e6, 5e6, 10e6, 18e6, 28e6)
GAIN_MAX = 73


def parse_mhz(s: str) -> float:
    return float(s.strip().lower().replace(",", ".").replace("mhz", "").replace("m", "")) * 1e6


class RfPage(QWidget):
    def __init__(self, on_back):
        super().__init__()
        self.on_back = on_back
        self.name = ""
        self.w = None
        self.src = None
        self.sim = {"mode": 2, "gain": 30, "bw": 18e6}
        self.cache: dict = {}
        self.header = H.TextLines(1)
        self.body = H.TextLines(14)
        self.console = H.ConsoleView(5)
        self.prompt = H.PromptLine()
        self.sep = H.Separator()
        self.keys = H.SoftKeyBar()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        for x in (self.header, self.body):
            lay.addWidget(x)
        lay.addWidget(self.console, 1)
        for x in (self.prompt, self.sep, self.keys):
            lay.addWidget(x)
        self._cb = None
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        self.keys.set_keys([
            Key("BANDA RF", lambda: self._ask("BANDA RF MHZ (0.2-28)", "%.3f" % (self._bw() / 1e6), self._set_bw)),
            Key("PRESET BW", self._cycle_bw),
            Key(lambda: dict(MODES)[self._mode()], self._cycle_mode, lambda: self._mode() != 0),
            Key("GUAD DB", lambda: self._ask("GUADAGNO MANUALE DB (0-73)", "%d" % self._gain(), self._set_gain)),
            Key("GUAD +5", lambda: self._bump(+5)),
            Key("GUAD -5", lambda: self._bump(-5)),
            Key("LEGGI", self._read_log),
            Key("INDIETRO", self.on_back)])
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("Esc"), self, activated=self.on_back)
        QTimer(self, interval=1000, timeout=self.refresh).start()

    # ---- collegamento al modulo ----
    def bind(self, name: str, w, src):
        self.name, self.w, self.src = name, w, src
        self.cache = {}
        self.sim = {"mode": 2, "gain": 30, "bw": 18e6}
        self.refresh()
        self.log("PANNELLO RF DELLA SCHEDA. F8 / ESC = INDIETRO", "info")
        self.log("NESSUN PREAMPLIFICATORE COMMUTABILE: IL GUADAGNO 0-73 DB INCLUDE LNA E MIXER", "info")

    def _sdr(self):
        return getattr(self.src, "sdr", None)

    def _call(self, fn_name: str, *a):
        sdr = self._sdr()
        if sdr is None:
            raise RuntimeError("sorgente simulata")
        return self.src._c(getattr(sdr, fn_name), *a)

    def status(self) -> dict:
        try:
            self.cache = self._call("ad_status")
        except Exception:  # noqa: BLE001
            pass
        return self.cache

    def _mode(self) -> int:
        if self._sdr() is None:
            return self.sim["mode"]
        st = self.cache or self.status()
        return int(st["gc_mode"][0]) if st else 2

    def _gain(self) -> int:
        if self._sdr() is None:
            return self.sim["gain"]
        st = self.cache or self.status()
        return int(st["rx_gain_db"][0]) if st else 30

    def _bw(self) -> float:
        if self._sdr() is None:
            return self.sim["bw"]
        st = self.cache or self.status()
        return float(st["rx_bw_hz"]) if st else 18e6

    # ---- azioni ----
    def log(self, text: str, kind: str = "info"):
        self.console.log(text, kind)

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
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE: %s" % e, "err")

    def _cancelled(self):
        self._cb = None
        self.setFocus()

    def _key(self, i: int):
        if self.prompt.active:
            self.prompt.end()
            self._cb = None
        self.keys.trigger(i)

    def _set_bw(self, s: str):
        hz = max(0.2e6, min(28e6, parse_mhz(s)))
        self._apply_bw(hz)

    def _apply_bw(self, hz: float):
        if self._sdr() is None:
            self.sim["bw"] = hz
        else:
            self._call("set_rx_bw", int(hz))
            try:
                self.src.flush(0.1)
            except Exception:  # noqa: BLE001
                pass
        self.cache = {}
        self.log("BANDA RF RICEVITORE: %.3f MHZ" % (hz / 1e6), "ok")
        self.refresh()

    def _cycle_bw(self):
        cur = self._bw()
        nxt = next((b for b in BW_PRESETS if b > cur * 1.001), BW_PRESETS[0])
        self._apply_bw(nxt)

    def _apply_gain(self, mode: int, gain: int):
        """Imposta modo e guadagno passando dal modulo, cosi' le sue impostazioni restano coerenti."""
        gain = max(0, min(GAIN_MAX, int(gain)))
        agc = mode != 0
        if self._sdr() is None:
            self.sim["mode"], self.sim["gain"] = mode, gain
        else:
            if agc:
                self.src.agc_mode = mode
            w = self.w
            try:
                if self.name == "rx":
                    w.rxgain = None if agc else gain
                    w._apply_rxgain()
                elif self.name == "wifi":
                    w.rxgain = None if agc else gain
                    w._apply_gain()
                elif self.name == "sa":
                    w._set(agc=agc, gain_db=gain)
                    self.src.set_gain(agc, gain)
                else:
                    self.src.set_gain(agc, gain)
            except Exception as e:  # noqa: BLE001
                self.log("ERRORE GUADAGNO: %s" % e, "err")
                return
        self.cache = {}
        self.log("GUADAGNO: %s%s" % (dict(MODES)[mode], "" if agc else " %d DB" % gain), "ok")
        self.refresh()

    def _cycle_mode(self):
        order = [m for m, _ in MODES]
        nxt = order[(order.index(self._mode()) + 1) % len(order)] if self._mode() in order else 2
        self._apply_gain(nxt, self._gain())

    def _set_gain(self, s: str):
        self._apply_gain(0, int(round(float(s.strip().lower().replace(",", ".").replace("db", "")))))

    def _bump(self, d: int):
        self._apply_gain(0, self._gain() + d)

    def _read_log(self):
        self.cache = {}
        st = self.status()
        if not st:
            self.log("NESSUNA LETTURA DALLA SCHEDA", "err")
            return
        self.log("LO %.6f MHZ  FS %.2f MS/S  BW %.2f MHZ  GUAD %d DB  RSSI %.1f DB  T %.1f C" % (
            st["rx_lo_hz"] / 1e6, st["rx_fs_hz"] / 1e6, st["rx_bw_hz"] / 1e6, st["rx_gain_db"][0], st["rssi_db"][0], st["temp_c"]), "info")

    # ---- visualizzazione ----
    def refresh(self):
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  PANNELLO RF DELLA SCHEDA  ", "white"), ("AD9363", "cyan")])
        b = self.body
        for i in range(14):
            b.set_line(i, [])
        if self._sdr() is None:
            b.set_line(0, [("SORGENTE SIMULATA: VALORI SOLO INDICATIVI", "red")])
            b.set_line(2, [("BANDA RF   ", "white"), ("%.3f MHZ" % (self.sim["bw"] / 1e6), "yellow")])
            b.set_line(3, [("MODO       ", "white"), (dict(MODES)[self.sim["mode"]], "yellow"),
                           ("    GUADAGNO %d DB" % self.sim["gain"], "yellow")])
            return
        st = self.status()
        if not st:
            b.set_line(0, [("SCHEDA NON RISPONDE", "red")])
            return
        mode = int(st["gc_mode"][0])
        b.set_line(0, [("RICEVITORE", "yellow")])
        b.set_line(2, [("LO RX      ", "white"), ("%.6f MHZ" % (st["rx_lo_hz"] / 1e6), "yellow")])
        b.set_line(3, [("FS RX      ", "white"), ("%.2f MS/S" % (st["rx_fs_hz"] / 1e6), "yellow")])
        b.set_line(4, [("BANDA RF   ", "white"), ("%.3f MHZ" % (st["rx_bw_hz"] / 1e6), "yellow")])
        b.set_line(5, [("MODO GUAD  ", "white"), (dict(MODES).get(mode, str(mode)), "green" if mode else "yellow")])
        b.set_line(6, [("GUADAGNO   ", "white"), ("%d DB" % st["rx_gain_db"][0], "yellow")])
        b.set_line(7, [("RSSI       ", "white"), ("%.1f DB" % st["rssi_db"][0], "cyan")])
        b.set_line(8, [("TEMPERATURA ", "white"), ("%.1f C" % st["temp_c"], "cyan")])
        b.set_line(10, [("TRASMETTITORE", "yellow")])
        b.set_line(11, [("LO TX      ", "white"), ("%.6f MHZ" % (st["tx_lo_hz"] / 1e6), "yellow"),
                        ("   ATT %.2f DB" % (st["tx_atten_mdb"][0] / 1000.0), "yellow")])
