"""Trasmettitore TornadoSDR (PL 0.6 / FW 0.19): sinottico della catena TX e comandi in stile HP 9845C.

Catena: PC -> UDP 50002 -> buffer DDR (256 MB) -> DMA -> DUC (CIC + FIR + semibanda + NCO) -> AD9363 TX.
Segnali: portante, AM, FM stretta/larga, SSB, OOK, 2-FSK, BPSK, QPSK oppure un file complex64 (I/Q float, fs = fs_in
della DUC). Il segnale e' ripetuto in ciclo dalla DDR.

Sicurezza: all'apertura il TX e' SPENTO e l'attenuazione e' al massimo; il TX parte solo con TRASMETTI (F7);
TX OFF (F8) e la chiusura del modulo spengono la DUC, fermano il DMA e rimettono l'attenuazione a 89,75 dB.
Sotto 10 dB di attenuazione il valore va confermato scrivendo '!' (es. 5!).

Si apre dall'app unica (F6) oppure da solo:  py lsdr_tx.py [--sim] [--ip 192.168.50.2]"""
from __future__ import annotations

import math
import os
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pyqtgraph as pg  # noqa: F401  (impostazioni grafiche comuni)
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

import hp9845 as H
import sa_core as S
import tx_engine as T
import tx_mod as M
from hp9845 import COL, Key
from tx_ddr import TxDdr

VERSION = "PL 0.6 / FW 0.19"
LO_MIN, LO_MAX = 70.0, 6000.0          # MHz (campo esteso del firmware; l'AD9363 e' specificato 325-3800 MHz)
ATT_MAX, ATT_WARN = 89.75, 10.0        # dB
AMP_MIN, AMP_MAX = -60.0, 0.0          # dBFS
MAX_FILE_SAMPLES = 60_000_000          # 240 MB nel buffer da 256 MB
SIGNALS = {"cw": "PORTANTE", "am": "AM", "nfm": "FM STRETTA", "wfm": "FM LARGA", "usb": "SSB USB", "lsb": "SSB LSB",
           "ook": "OOK", "fsk": "2-FSK", "bpsk": "BPSK", "qpsk": "QPSK", "file": "FILE"}
DEV_DEFAULT = {"nfm": 3000.0, "wfm": 75000.0, "fsk": 2400.0}
DEFAULTS = dict(lo=433.92, atten=40.0, amp=-6.0, mode="cw", khz=100.0, tone=1000.0, depth=0.8, dev=3000.0, baud=2400.0,
                text="TORNADO", R=16, hb=True, path="")


def num(s: str) -> float:
    return float(s.strip().lower().replace(",", ".").replace("db", "").replace("mhz", "").replace("khz", "")
                 .replace("hz", "").replace("dbfs", "").replace("%", ""))


# ------------------------------------------------------------------ segnali --------------------------------

def make_iq(cfg: dict, fs: float) -> np.ndarray:
    """I/Q in banda base alla frequenza d'ingresso della DUC, picco 1,0 (l'ampiezza in dBFS la applica TxDdr)."""
    mode = cfg["mode"]
    if mode == "file":
        p = cfg["path"]
        if not p or not os.path.isfile(p):
            raise ValueError("FILE NON TROVATO: %s" % (p or "(nessuno)"))
        n = os.path.getsize(p) // 8
        if n < 32:
            raise ValueError("FILE TROPPO CORTO (SERVONO ALMENO 32 CAMPIONI COMPLEX64)")
        if n > MAX_FILE_SAMPLES:
            raise ValueError("FILE TROPPO LUNGO: %d CAMPIONI, MASSIMO %d" % (n, MAX_FILE_SAMPLES))
        iq = np.fromfile(p, np.complex64)
        pk = float(np.max(np.abs(iq)))
        return iq / pk if pk > 1.0 else iq
    if mode == "cw":
        n = 960
        if abs(cfg["khz"]) * 1e3 >= fs / 2:
            raise ValueError("OFFSET OLTRE LA META' DI FS_IN (%.0f KHZ)" % (fs / 2e3))
        f = round(cfg["khz"] * 1e3 / fs * n) * fs / n
        return np.exp(2j * np.pi * f / fs * np.arange(n))
    a = SimpleNamespace(sec=1.0, tone=cfg["tone"], wav=None, depth=cfg["depth"], lsb=(mode == "lsb"), khz=cfg["khz"],
                        baud=cfg["baud"], text=cfg["text"] or None, dev=cfg["dev"])
    iq = M.make({"usb": "ssb", "lsb": "ssb"}.get(mode, mode), fs, a)
    return iq / max(1e-9, float(np.max(np.abs(iq))))


# ------------------------------------------------------------------ scheda simulata -------------------------

class SimSdr:
    """Registri e comandi minimi della scheda per provare il modulo senza hardware."""

    def __init__(self):
        self.lo, self.att, self.running = 433.92e6, 89750, False
        self.regs: dict = {}
        self.addr = ("sim", 0)

    def ad_status(self):
        return {"ready": 1, "fdd": 1, "tx_lo_hz": int(self.lo), "tx_atten_mdb": (self.att, self.att), "tx_bw_hz": 18000000,
                "tx_fs_hz": 30720000, "temp_c": 41.0}

    def set_tx_lo(self, hz): self.lo = float(hz)

    def set_tx_atten(self, ch, mdb): self.att = int(mdb)

    def duc_status(self):
        return {"running": self.running, "busy": False, "ovf_fir": False, "ovf_hb": False, "ovf_cic": False,
                "ovf_mix": False, "underrun_seen": False, "underruns": 0}

    def close(self): pass


class SimDdr:
    """Come TxDdr, senza rete."""

    def __init__(self, sdr: SimSdr):
        self.sdr, self.pkts, self.bytes, self.active, self.loop = sdr, 0, 0, False, True

    def play(self, iq, loop=True, duc=None, amp_db=0.0):
        n = len(iq) - len(iq) % 32
        self.bytes, self.pkts, self.active, self.sdr.running = 4 * n, -(-4 * n // 1456), True, True
        return {"samples": n, "fs_in": (duc or T.DucConfig()).fs_in()}

    def stop(self):
        self.active, self.sdr.running = False, False

    def status(self):
        return {"pkts": self.pkts, "bytes": self.bytes, "bad": 0, "gaps": 0, "overflow": 0, "last_seq": self.pkts,
                "queued": 0, "prod": self.bytes, "cons": self.bytes if self.active else 0, "dma_status": 1 if self.active else 0,
                "dma_ctrl": 3 if self.active else 0, "tx_status": 0, "dma_active": self.active, "dma_done": False,
                "dma_err": False, "starved": 0}


# ------------------------------------------------------------------ sinottico ------------------------------

class Chain(QWidget):
    """Disegno del sinottico TX: PC -> DDR/DMA -> DUC -> AD9363 -> uscita RF."""

    def __init__(self):
        super().__init__()
        self.d: dict = {}
        self.setMinimumHeight(260)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        d = self.d
        if not d:
            return
        fm = QFontMetrics(self.font())
        p.setFont(self.font())
        W = self.width()
        n, gap, mx = 5, 34, 10
        bw = (W - 2 * mx - gap * (n - 1)) / n
        lh = fm.height()
        top, bh = 8, lh * 8 + 16

        def txt(x, y, s, col="white"):
            p.setPen(QColor(COL[col]))
            p.drawText(int(x), int(y), s)

        def box(i, title, lines, flag=None, active=True, title_col=None):
            x = mx + i * (bw + gap)
            pen = QPen(QColor(COL["white"]), 2 if active else 1)
            if not active:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(x, top, bw, bh))
            p.fillRect(QRectF(x, top, bw, lh + 4), QColor(COL[title_col or ("white" if active else "blue")]))
            p.setPen(QColor(COL["black"] if (active or title_col) else COL["white"]))
            p.drawText(QRectF(x, top, bw, lh + 4), Qt.AlignmentFlag.AlignCenter, title)
            y = top + lh * 2 + 6
            for s, col in lines:
                txt(x + 8, y, fm.elidedText(s, Qt.TextElideMode.ElideRight, int(bw - 12)), col)
                y += lh
            if flag is not None:
                label, bad = flag
                txt(x + 8, top + bh - 8, label, "white")
                s, col = ("SI", "red") if bad else ("NO", "green")
                txt(x + bw - 8 - fm.horizontalAdvance(s), top + bh - 8, s, col)

        def arrow(i):
            x0 = mx + (i + 1) * bw + i * gap
            x1, y = x0 + gap, top + bh / 2
            p.setPen(QPen(QColor(COL["white"]), 2))
            p.drawLine(int(x0), int(y), int(x1) - 6, int(y))
            p.drawLine(int(x1) - 6, int(y) - 5, int(x1), int(y))
            p.drawLine(int(x1) - 6, int(y) + 5, int(x1), int(y))

        on = d["on"]
        mb = d["bytes"] / 1e6
        box(0, "PC > UDP 50002", [("PACCHETTI %d" % d["pkts"], "yellow"), ("BYTE %.2f MB" % mb, "yellow"),
                                  ("ERRATI %d  SALTI %d" % (d["bad"], d["gaps"]), "red" if d["bad"] or d["gaps"] else "green"),
                                  ("%s" % d["sig"], "cyan")], flag=("OVERFLOW", d["overflow"] > 0))
        mode = {0: "UNA VOLTA", 1: "CICLICO", 2: "FLUSSO"}.get((d["dma_ctrl"] >> 1) & 3, "?")
        box(1, "DDR TX 256 MB", [("DMA %s" % ("ATTIVO" if d["dma_active"] else "FERMO"), "green" if d["dma_active"] else "white"),
                                 ("MODO %s" % mode, "yellow"), ("PROD %d" % d["prod"], "cyan"), ("CONS %d" % d["cons"], "cyan"),
                                 ("A SECCO %d" % d["starved"], "yellow")], flag=("ERRORE DMA", d["dma_err"]))
        du = d["duc"]
        sat = du["ovf_fir"] or du["ovf_hb"] or du["ovf_cic"] or du["ovf_mix"]
        box(2, "DUC R=%d%s" % (d["R"], " /2" if d["hb"] else ""),
            [("CIC 5 STADI + FIR", "yellow"), ("SEMIBANDA %s" % ("SI" if d["hb"] else "NO"), "yellow"),
             ("FS IN %.4f" % (d["fs_in"] / 1e6), "cyan"), ("FS OUT 30.7200", "cyan"),
             ("%s  VUOTI %d" % ("IN FUNZIONE" if du["running"] else "FERMA", du["underruns"]), "green" if du["running"] else "white")],
            flag=("SATURAZIONE", sat))
        box(3, "AD9363 TX", [("LO %.4f MHZ" % (d["lo"] / 1e6), "yellow"), ("ATT %.2f DB" % d["att"], "yellow"),
                             ("BW %.1f MHZ" % (d["tx_bw"] / 1e6), "cyan"), ("FS %.2f MS/S" % (d["tx_fs"] / 1e6), "cyan"),
                             ("TEMP %.0f C" % d["temp"], "white")])
        box(4, "USCITA RF", [("TX ACCESO" if on else "TX SPENTO", "red" if on else "green"), (d["sig"], "yellow"),
                             (d["rf"], "cyan"), ("AMP %.1f DBFS" % d["amp"], "yellow")], title_col="red" if on else None)
        for i in range(4):
            arrow(i)
        y = top + bh + lh * 2
        txt(mx, y, "STATO ", "white")
        s = "TRASMISSIONE IN CORSO" if on else "TX SPENTO: ATTENUAZIONE AL MASSIMO, DUC E DMA FERMI"
        txt(mx + fm.horizontalAdvance("STATO "), y, s, "red" if on else "green")
        txt(mx, y + lh + 2, d["note"], "white")


# ------------------------------------------------------------------ finestra --------------------------------

class TxWindow(QWidget):
    _done = Signal(bool, object, str)
    _polled = Signal(object)

    def __init__(self, src, label: str = "", ddr=None):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - TRASMETTITORE TORNADOSDR")
        self.src, self.label = src, label
        self.sim = getattr(src, "sdr", None) is None
        self.sdr = SimSdr() if self.sim else src.sdr
        self.t = ddr or (SimDdr(self.sdr) if self.sim else TxDdr(self.sdr))
        self.cfg = dict(DEFAULTS)
        self.on, self.busy, self.polling, self._cb, self._ok = False, False, False, None, ""
        self.fs_in = T.DucConfig(R=self.cfg["R"], hb=self.cfg["hb"]).fs_in()
        self.header, self.chain = H.TextLines(1), Chain()
        self.info = H.TextLines(3)
        self.console, self.prompt = H.ConsoleView(4), H.PromptLine()
        self.sep, self.keys, self.status = H.Separator(), H.SoftKeyBar(), H.TextLines(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        for w in (self.header, self.chain, self.info, self.console, self.prompt, self.sep, self.keys, self.status):
            lay.addWidget(w)
        lay.setStretch(1, 1)
        self._build_menus()
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        self._done.connect(self._finished)
        self._polled.connect(self._show_state)
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("Esc"), self, activated=lambda: self._goto("main"))
        self.crt = H.CrtOverlay(self, H.CrtSettings())
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  TRASMETTITORE  ", "white"), (VERSION, "cyan")])
        self.prompt.set_hint("USA I SOFTKEY (F1-F8)")
        self.state: dict = {}
        self._goto("main")
        self.log("TX SPENTO. ATTENUAZIONE %.2f DB (SOTTO %.0f DB SERVE '!')." % (self.cfg["atten"], ATT_WARN), "info")
        self.log("TRASMETTI SOLO SU FREQUENZE E POTENZE AUTORIZZATE, CON CARICO O ANTENNA ADATTI.", "warn")
        self._redraw()
        self.poll()
        self._t = QTimer(self, interval=700, timeout=self.poll)
        self._t.start()

    # ---- esecuzione in secondo piano ----
    def _c(self, fn, *a):
        return self.src._c(fn, *a) if hasattr(self.src, "_c") else fn(*a)

    def log(self, t, k="info"):
        self.console.log(t, k)

    def _bg(self, job, ok: str = ""):
        if self.busy:
            self.log("OPERAZIONE IN CORSO: ATTENDI.", "warn")
            return
        self.busy, self._ok = True, ok

        def work():
            try:
                self._done.emit(True, self._c(job), "")
            except Exception as e:  # noqa: BLE001
                self._done.emit(False, None, str(e))
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, good: bool, res, err: str):
        self.busy = False
        if good:
            if self._ok:
                self.log(self._ok, "ok")
        else:
            self.log("ERRORE: %s" % err, "err")
        self.poll()

    # ---- stato ----
    def _read(self):
        st = self.sdr.ad_status()
        d = {"lo": float(st["tx_lo_hz"]), "att": st["tx_atten_mdb"][0] / 1000.0, "tx_bw": float(st["tx_bw_hz"]),
             "tx_fs": float(st["tx_fs_hz"]), "temp": float(st["temp_c"])}
        d.update(self.t.status())
        d["duc"] = self.sdr.duc_status() if self.sim else T.duc_status(self.sdr)
        return d

    def poll(self):
        if self.busy or self.polling:
            return
        self.polling = True

        def work():
            try:
                self._polled.emit(self._c(self._read))
            except Exception as e:  # noqa: BLE001
                self._polled.emit(str(e))
        threading.Thread(target=work, daemon=True).start()

    def _show_state(self, d):
        self.polling = False
        if isinstance(d, str):
            self.status.set_line(0, " ERRORE LETTURA SCHEDA: %s" % d, "red")
            return
        if self.busy:                                   # lettura vecchia: un comando e' in corso
            return
        self.state = d
        self.on = bool(d["duc"]["running"] and d["dma_active"])
        self._redraw()

    def _rf_text(self) -> str:
        c, lo = self.cfg, self.cfg["lo"]
        if c["mode"] == "cw":
            return "%.6f MHZ" % (lo + c["khz"] / 1e3)
        return "CENTRO %.6f MHZ" % lo

    def _redraw(self):
        c, s = self.cfg, self.state
        duc0 = {"running": False, "ovf_fir": False, "ovf_hb": False, "ovf_cic": False, "ovf_mix": False, "underruns": 0}
        d = {"pkts": 0, "bytes": 0, "bad": 0, "gaps": 0, "overflow": 0, "dma_ctrl": 0, "dma_active": False, "dma_err": False,
             "prod": 0, "cons": 0, "starved": 0, "lo": c["lo"] * 1e6, "att": ATT_MAX, "tx_bw": 0.0, "tx_fs": 30.72e6, "temp": 0.0,
             "duc": duc0}
        d.update(s)
        du = d["duc"]
        d.update(on=self.on, R=c["R"], hb=c["hb"], fs_in=self.fs_in, sig=SIGNALS[c["mode"]], rf=self._rf_text(), amp=c["amp"],
                 note="F7 TRASMETTI GENERA IL SEGNALE E ACCENDE IL TX. F8 TX OFF SPEGNE SUBITO.")
        self.chain.d = d
        self.chain.update()
        mode = c["mode"]
        par = {"cw": "OFFSET %.1f KHZ" % c["khz"], "am": "TONO %.0f HZ  PROF %.0f%%" % (c["tone"], c["depth"] * 100),
               "nfm": "TONO %.0f HZ  DEV %.0f HZ" % (c["tone"], c["dev"]), "wfm": "TONO %.0f HZ  DEV %.0f HZ" % (c["tone"], c["dev"]),
               "usb": "TONO %.0f HZ" % c["tone"], "lsb": "TONO %.0f HZ" % c["tone"], "ook": "BAUD %.0f  TESTO %s" % (c["baud"], c["text"] or "PRBS"),
               "fsk": "BAUD %.0f  DEV %.0f HZ  TESTO %s" % (c["baud"], c["dev"], c["text"] or "PRBS"),
               "bpsk": "BAUD %.0f  TESTO %s" % (c["baud"], c["text"] or "PRBS"), "qpsk": "BAUD %.0f  TESTO %s" % (c["baud"], c["text"] or "PRBS"),
               "file": os.path.basename(c["path"]) or "(NESSUN FILE)"}[mode]
        self.info.set_line(0, [(" LO TX ", "white"), ("%.6f MHZ" % c["lo"], "yellow"), ("   ATT ", "white"), ("%.2f DB" % c["atten"], "yellow"),
                               ("   AMP ", "white"), ("%.1f DBFS" % c["amp"], "yellow"), ("   R DUC ", "white"), ("%d" % c["R"], "yellow"),
                               ("   FS IN ", "white"), ("%.4f MS/S" % (self.fs_in / 1e6), "cyan")])
        self.info.set_line(1, [(" SEGNALE ", "white"), (SIGNALS[mode], "yellow"), ("   ", "white"), (par, "cyan")])
        self.info.set_line(2, [(" USCITA ", "white"), (self._rf_text(), "cyan"), ("   TX ", "white"),
                               ("ACCESO" if self.on else "SPENTO", "red" if self.on else "green")])
        self.status.set_line(0, [(" SORGENTE ", "white"), (self.label or "-", "cyan"),
                                 ("  (SCHEDA SIMULATA)" if self.sim else "", "yellow"), ("  OCCUPATO" if self.busy else "", "yellow")])

    # ---- comandi ----
    def _duc(self) -> T.DucConfig:
        return T.DucConfig(R=self.cfg["R"], hb=self.cfg["hb"])

    def _prepare(self):
        """Inizializza l'AD9363 in FDD se serve (come tx_ddr.py)."""
        if self.sim:
            return
        st = self.sdr.ad_status()
        if not st["ready"] or not st["fdd"]:
            self.sdr.ad_init(fdd=True)
            self.sdr.set_rate(T.FS_AD)
            self.sdr.tune()

    def _att_mdb(self) -> int:
        return int(round(self.cfg["atten"] / 0.25)) * 250

    def transmit(self):
        cfg = dict(self.cfg)
        try:
            duc = T.DucConfig(R=cfg["R"], hb=cfg["hb"])
            iq = make_iq(cfg, duc.fs_in())                 # errori di parametri/file prima di toccare la scheda
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE: %s" % e, "err")
            return
        att = self._att_mdb()

        def job():
            self._prepare()
            self.sdr.set_tx_lo(int(round(cfg["lo"] * 1e6)))
            self.sdr.set_tx_atten(0, att)
            return self.t.play(iq, loop=True, duc=duc, amp_db=cfg["amp"])
        self.fs_in = duc.fs_in()
        self.on = True
        self._bg(job, "TX ACCESO: %s SU %s, ATT %.2f DB, AMP %.1f DBFS" % (SIGNALS[cfg["mode"]], self._rf_text(), cfg["atten"], cfg["amp"]))

    def tx_off(self):
        def job():
            self.t.stop()
            self.sdr.set_tx_atten(0, int(ATT_MAX * 1000))
        self.on = False
        if self.busy:
            self.busy = False                                # lo spegnimento ha la precedenza su un caricamento in corso
        self._bg(job, "TX SPENTO: DUC E DMA FERMI, ATTENUAZIONE %.2f DB" % ATT_MAX)

    def _retx(self):
        if self.on:
            self.transmit()
        else:
            self._redraw()

    def set_lo(self, s: str):
        v = num(s)
        if not LO_MIN <= v <= LO_MAX:
            raise ValueError("LO TX TRA %.0f E %.0f MHZ" % (LO_MIN, LO_MAX))
        self.cfg["lo"] = v
        if self.on:
            self._bg(lambda: self.sdr.set_tx_lo(int(round(v * 1e6))), "LO TX %.6f MHZ" % v)
        self._redraw()
        if not self.on:
            self.log("LO TX %.6f MHZ (SI APPLICA A TRASMETTI)" % v, "ok")

    def set_atten(self, s: str):
        force = s.strip().endswith("!")
        v = num(s.strip().rstrip("!"))
        if not 0.0 <= v <= ATT_MAX:
            raise ValueError("ATTENUAZIONE TRA 0 E %.2f DB" % ATT_MAX)
        if v < ATT_WARN and not force:
            raise ValueError("SOTTO %.0f DB DI ATTENUAZIONE LA POTENZA E' ALTA: SCRIVI %g! PER CONFERMARE" % (ATT_WARN, v))
        self.cfg["atten"] = round(v / 0.25) * 0.25
        if self.on:
            mdb = self._att_mdb()
            self._bg(lambda: self.sdr.set_tx_atten(0, mdb), "ATTENUAZIONE %.2f DB" % self.cfg["atten"])
        else:
            self.log("ATTENUAZIONE %.2f DB (SI APPLICA A TRASMETTI)" % self.cfg["atten"], "ok")
        self._redraw()

    def set_amp(self, s: str):
        v = num(s)
        if not AMP_MIN <= v <= AMP_MAX:
            raise ValueError("AMPIEZZA TRA %.0f E %.0f DBFS" % (AMP_MIN, AMP_MAX))
        self.cfg["amp"] = v
        self._retx()
        self.log("AMPIEZZA %.1f DBFS" % v, "ok")

    def set_mode(self, mode: str):
        self.cfg["mode"] = mode
        if mode in DEV_DEFAULT:
            self.cfg["dev"] = DEV_DEFAULT[mode]
        if mode in ("ook", "fsk", "bpsk", "qpsk"):
            self.cfg["baud"] = max(self.cfg["baud"], 100.0)
        self._goto("main")
        self.log("SEGNALE: %s" % SIGNALS[mode], "ok")
        if mode == "file" and not self.cfg["path"]:
            self.log("SCEGLI IL FILE CON F6 (COMPLEX64, FS = FS IN)", "warn")
        self._retx()

    def set_file(self, s: str):
        p = s.strip().strip('"')
        if not os.path.isfile(p):
            raise ValueError("FILE NON TROVATO")
        self.cfg["path"], self.cfg["mode"] = p, "file"
        self.log("FILE %s: %d CAMPIONI A FS IN %.4f MS/S" % (os.path.basename(p), os.path.getsize(p) // 8, self.fs_in / 1e6), "ok")
        self._retx()

    def _param(self, key, lo, hi, label, conv=float, scale=1.0):
        def f(s: str):
            v = num(s) * scale
            if not lo <= v <= hi:
                raise ValueError("%s TRA %g E %g" % (label, lo, hi))
            self.cfg[key] = conv(v)
            if key == "R":
                self.fs_in = self._duc().fs_in()
            self._retx()
            self.log("%s = %g" % (label, self.cfg[key]), "ok")
        return f

    def set_text(self, s: str):
        self.cfg["text"] = s.strip().upper()[:32]
        self._retx()

    # ---- interfaccia ----
    def _ask(self, label, initial, cb):
        self._cb = cb
        self.prompt.begin(label, initial)

    def _accepted(self, text):
        cb, self._cb = self._cb, None
        self.setFocus()
        if cb and (text.strip() or cb == self.set_text):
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

    def _build_menus(self):
        c = self.cfg
        sig = lambda m, lab: Key(lab, lambda: self.set_mode(m), lambda: c["mode"] == m)  # noqa: E731
        self.menus = {
            "main": [
                Key("FREQ TX", lambda: self._ask("LO TX MHZ (%.0f-%.0f)" % (LO_MIN, LO_MAX), "%g" % c["lo"], self.set_lo)),
                Key("ATTEN DB", lambda: self._ask("ATTENUAZIONE DB (0-%.2f, SOTTO %.0f SERVE '!')" % (ATT_MAX, ATT_WARN), "%g" % c["atten"], self.set_atten)),
                Key("SEGNALE", lambda: self._goto("sig1")), Key("PARAMETRI", lambda: self._goto("par")),
                Key("AMPIEZZA", lambda: self._ask("AMPIEZZA DBFS (%.0f..%.0f)" % (AMP_MIN, AMP_MAX), "%g" % c["amp"], self.set_amp)),
                Key("FILE CF32", lambda: self._ask("FILE COMPLEX64 (PERCORSO)", c["path"], self.set_file), lambda: c["mode"] == "file"),
                Key(lambda: "TX ACCESO" if self.on else "TRASMETTI", self.transmit, lambda: self.on), Key("TX OFF", self.tx_off)],
            "sig1": [sig("cw", "PORTANTE"), sig("am", "AM"), sig("nfm", "FM STRETTA"), sig("wfm", "FM LARGA"), sig("usb", "SSB USB"),
                     sig("lsb", "SSB LSB"), Key("ALTRI >", lambda: self._goto("sig2")), Key("INDIETRO", lambda: self._goto("main"))],
            "sig2": [sig("ook", "OOK"), sig("fsk", "2-FSK"), sig("bpsk", "BPSK"), sig("qpsk", "QPSK"), Key(), Key(),
                     Key("< PRIMI", lambda: self._goto("sig1")), Key("INDIETRO", lambda: self._goto("main"))],
            "par": [
                Key("OFFSET KHZ", lambda: self._ask("OFFSET PORTANTE KHZ", "%g" % c["khz"], self._param("khz", -400.0, 400.0, "OFFSET KHZ"))),
                Key("TONO HZ", lambda: self._ask("TONO AUDIO HZ (50-8000)", "%g" % c["tone"], self._param("tone", 50.0, 8000.0, "TONO HZ"))),
                Key("PROF AM %", lambda: self._ask("PROFONDITA' AM % (1-100)", "%g" % (c["depth"] * 100), self._param("depth", 0.01, 1.0, "PROF AM", scale=0.01))),
                Key("DEV HZ", lambda: self._ask("DEVIAZIONE HZ (100-200000)", "%g" % c["dev"], self._param("dev", 100.0, 200000.0, "DEV HZ"))),
                Key("BAUD", lambda: self._ask("BAUD (50-100000)", "%g" % c["baud"], self._param("baud", 50.0, 100000.0, "BAUD"))),
                Key("R DUC", lambda: self._ask("R DELLA DUC (4-256)", "%d" % c["R"], self._param("R", 4, 256, "R DUC", conv=int))),
                Key("TESTO", lambda: self._ask("TESTO DEI DATI (VUOTO = PRBS)", c["text"], self.set_text)),
                Key("INDIETRO", lambda: self._goto("main"))]}

    def stop_all(self):
        """Spegnimento di sicurezza, senza passare dal thread (chiusura)."""
        try:
            self._c(self.t.stop)
            self._c(self.sdr.set_tx_atten, 0, int(ATT_MAX * 1000))
        except Exception as e:  # noqa: BLE001
            print("spegnimento TX:", e)
        self.on = False

    def closeEvent(self, ev):  # noqa: N802
        self._t.stop()
        self.stop_all()
        super().closeEvent(ev)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--sim", action="store_true")
    ap.add_argument("--grab", default="")
    a = ap.parse_args(argv)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    H.apply_hp_theme(app)
    if a.sim:
        src, label = S.SimSource(), "SIMULATA"
    else:
        src, label = S.BoardSource.connect(a.ip, S.DEFAULT_FS, log=print), a.ip
    w = TxWindow(src, label)
    if a.grab:
        w.resize(1400, 760)
        w.show()
        QTimer.singleShot(300, lambda: (w.cfg.update(mode="nfm", lo=433.92), w.set_mode("nfm"), w.transmit()))

        def fin():
            w.grab().save(a.grab)
            print("schermata salvata:", a.grab)
            w.close()
            app.quit()
        QTimer.singleShot(1500, fin)
    else:
        w.showMaximized()
    rc = app.exec()
    try:
        src.close()
    except Exception:  # noqa: BLE001
        pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
