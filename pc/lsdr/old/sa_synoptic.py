"""Sinottico della FPGA: schema a blocchi della catena RX/TX, cliccabile, con i parametri di ogni blocco,
lo stato letto dalla scheda (saturazioni, clock) e l'uscita (spettro dalla FFT o cattura nel tempo)."""
from __future__ import annotations

import math
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSpinBox, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

import sa_engine as E
from lsdr_net import StreamRx
from tornado_ui import MONO_FAMILY, P, TRACE_COLORS, Card, dim, h2, icon, qcolor, style_pyqtgraph

# blocchi: chiave -> (colonna, riga, colonne occupate, titolo)
BLOCKS = {
    "ad":   (0, 0, 1, "AD9363 RX"),
    "lvds": (1, 0, 1, "Interfaccia LVDS"),
    "nco":  (2, 0, 1, "NCO + mixer"),
    "cic":  (3, 0, 1, "CIC"),
    "fir":  (4, 0, 1, "FIR"),
    "hb":   (5, 0, 1, "Semibanda /2"),
    "tx":   (0, 1, 1, "Sorgente TX"),
    "rtr":  (1, 1, 5, "Router dei punti di prelievo"),
    "cap":  (1, 2, 1, "Cattura"),
    "fft":  (2, 2, 1, "FFT / IFFT"),
    "tr":   (3, 2, 1, "Tracce"),
    "str":  (4, 2, 1, "Streaming"),
    "pc":   (5, 2, 1, "PC (Ethernet)"),
}
# pagina del PL (etichetta nella mappa dei blocchi) che realizza ogni blocco del diagramma
BLOCK_PAGE = {"lvds": "ADIF", "tx": "ADIF", "nco": "DSP0", "cic": "DSP0", "fir": "DSP0", "hb": "DSP0",
              "rtr": "RTR0", "cap": "CAPD", "fft": "FFT0", "tr": "FFT0", "str": "STR0"}
# prelievi verso il router: blocco -> etichetta delle sorgenti
TAPS = {"lvds": "1", "nco": "3", "cic": "4", "fir": "5", "hb": "6"}


class Diagram(QWidget):
    selected = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(372)
        self.sel = "ad"
        self.lines: dict[str, list[str]] = {k: [] for k in BLOCKS}
        self.flags: dict[str, str] = {}          # chiave -> "err" | "ok" | "off"
        self.vers: dict[str, str] = {}           # chiave -> "v3" (versione della pagina nel PL)
        self.setMouseTracking(True)

    def set_info(self, lines: dict[str, list[str]], flags: dict[str, str], vers: dict[str, str] | None = None) -> None:
        self.lines, self.flags = lines, flags
        if vers is not None:
            self.vers = vers
        self.update()

    def _rects(self) -> dict[str, QRectF]:
        m, gx, gy = 14.0, 22.0, 46.0
        w = (self.width() - 2 * m - 5 * gx) / 6
        h = (self.height() - 2 * m - 2 * gy) / 3
        out = {}
        for k, (c, r, cs, _) in BLOCKS.items():
            out[k] = QRectF(m + c * (w + gx), m + r * (h + gy), cs * w + (cs - 1) * gx, h)
        return out

    def mousePressEvent(self, e) -> None:  # noqa: N802
        for k, r in self._rects().items():
            if r.contains(e.position()):
                self.sel = k
                self.update()
                self.selected.emit(k)
                return

    @staticmethod
    def _arrow(p: QPainter, a: QPointF, b: QPointF, col: QColor, dash: bool = False) -> None:
        pen = QPen(col, 1.4, Qt.PenStyle.DashLine if dash else Qt.PenStyle.SolidLine)
        p.setPen(pen)
        p.drawLine(a, b)
        v = b - a
        ln = math.hypot(v.x(), v.y()) or 1.0
        ux, uy = v.x() / ln, v.y() / ln
        s = 7.0
        tip = QPolygonF([b, QPointF(b.x() - s * ux + s * 0.5 * uy, b.y() - s * uy - s * 0.5 * ux),
                         QPointF(b.x() - s * ux - s * 0.5 * uy, b.y() - s * uy + s * 0.5 * ux)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPolygon(tip)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), qcolor(P.canvas))
        R = self._rects()
        edge = qcolor(P.text_dim)
        # catena RX
        chain = ["ad", "lvds", "nco", "cic", "fir", "hb"]
        for a, b in zip(chain[:-1], chain[1:]):
            ra, rb = R[a], R[b]
            self._arrow(p, QPointF(ra.right(), ra.center().y()), QPointF(rb.left(), rb.center().y()), edge)
        # TX verso l'AD9363
        self._arrow(p, QPointF(R["tx"].center().x(), R["tx"].top()), QPointF(R["ad"].center().x(), R["ad"].bottom()), edge)
        # prelievi verso il router
        p.setFont(self.font())
        for k, lab in TAPS.items():
            x = R[k].center().x()
            self._arrow(p, QPointF(x, R[k].bottom()), QPointF(x, R["rtr"].top()), qcolor(P.accent), dash=True)
            p.setPen(qcolor(P.accent))
            p.drawText(QPointF(x + 6, R[k].bottom() + 26), lab)
        # router verso le destinazioni
        for k in ("cap", "fft", "str"):
            x = R[k].center().x()
            self._arrow(p, QPointF(x, R["rtr"].bottom()), QPointF(x, R[k].top()), edge)
        self._arrow(p, QPointF(R["fft"].right(), R["fft"].center().y()), QPointF(R["tr"].left(), R["tr"].center().y()), edge)
        self._arrow(p, QPointF(R["tr"].right(), R["tr"].center().y()), QPointF(R["str"].left(), R["str"].center().y()), edge)
        self._arrow(p, QPointF(R["str"].right(), R["str"].center().y()), QPointF(R["pc"].left(), R["pc"].center().y()), edge)
        # blocchi
        title_font = QFont(self.font())
        title_font.setBold(True)
        for k, r in R.items():
            sel = k == self.sel
            fl = self.flags.get(k, "")
            p.setPen(QPen(qcolor(P.accent) if sel else qcolor(P.border), 2.0 if sel else 1.2))
            p.setBrush(qcolor(P.raised) if sel else qcolor(P.panel))
            p.drawRoundedRect(r, 8, 8)
            p.setFont(title_font)
            p.setPen(qcolor(P.text) if fl != "off" else qcolor(P.text_dim))
            p.drawText(QRectF(r.left() + 10, r.top() + 6, r.width() - 30, 20), Qt.AlignmentFlag.AlignLeft, BLOCKS[k][3])
            p.setFont(self.font())
            p.setPen(qcolor(P.text_dim))
            for i, ln in enumerate(self.lines.get(k, [])[:3]):
                p.drawText(QRectF(r.left() + 10, r.top() + 27 + 16 * i, r.width() - 16, 17),
                           Qt.AlignmentFlag.AlignLeft, ln)
            if self.vers.get(k):
                p.setPen(qcolor(P.text_dim))
                p.drawText(QRectF(r.left(), r.top() + 6, r.width() - 26, 20), Qt.AlignmentFlag.AlignRight,
                           self.vers[k])
            if fl in ("err", "ok"):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(qcolor(P.danger if fl == "err" else P.ok))
                p.drawEllipse(QPointF(r.right() - 12, r.top() + 13), 5, 5)
        p.end()


class SynopticPage(QWidget):
    """Pagina 'Sinottico FPGA'. host = finestra principale (connessione, arresto dell'analizzatore)."""

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self.c = E.Chain()
        self.cg, self.enbw = E.window_q(self.c.window, 1 << self.c.log2n)[1:]
        self.lo_actual = self.c.lo_hz
        self.st = E.ChainStatus()
        self.ad = {}
        self.pl_map: list[dict] = []             # mappa dei blocchi letta dalla scheda ([] = non disponibile)
        self.fw_info: dict = {}
        self.dirty = False
        self.rx: StreamRx | None = None
        self.worker = None
        self.spec_on = False
        self._busy = False
        self._t_ad = 0.0
        self._build()
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self._poll_status)
        self._refresh_all()

    # --- costruzione -------------------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        vs = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(vs)

        top = Card()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(14, 12, 14, 12)
        hl = QHBoxLayout()
        hl.addWidget(h2("Catena nella FPGA"))
        hl.addStretch(1)
        self.state_lbl = dim("")
        hl.addWidget(self.state_lbl)
        tv.addLayout(hl)
        self.diag = Diagram()
        self.diag.selected.connect(self._select)
        tv.addWidget(self.diag, 1)
        vs.addWidget(top)

        hs = QSplitter(Qt.Orientation.Horizontal)
        vs.addWidget(hs)
        vs.setSizes([420, 480])

        # uscita
        out = Card()
        ov = QVBoxLayout(out)
        ov.setContentsMargins(14, 12, 14, 12)
        bar = QHBoxLayout()
        bar.addWidget(h2("Uscita"))
        self.view = QComboBox()
        self.view.addItems(["Spettro (FFT e tracce)", "Cattura nel tempo (I/Q)"])
        self.view.currentIndexChanged.connect(self._view_changed)
        bar.addWidget(self.view)
        bar.addStretch(1)
        self.btn_spec = QPushButton("  Avvia spettro")
        self.btn_spec.setIcon(icon("play"))
        self.btn_spec.clicked.connect(self.toggle_spectrum)
        self.btn_cap = QPushButton("  Cattura")
        self.btn_cap.setIcon(icon("image"))
        self.btn_cap.clicked.connect(self.do_capture)
        bar.addWidget(self.btn_spec)
        bar.addWidget(self.btn_cap)
        ov.addLayout(bar)
        self.plot = pg.PlotWidget()
        style_pyqtgraph(self.plot)
        self.plot.hideButtons()
        self.cur = [self.plot.plot(pen=pg.mkPen(TRACE_COLORS[0], width=1)),
                    self.plot.plot(pen=pg.mkPen(TRACE_COLORS[1], width=1))]
        ov.addWidget(self.plot, 1)
        self.out_lbl = QLabel("")
        self.out_lbl.setStyleSheet("font-family: %s;" % MONO_FAMILY)
        ov.addWidget(self.out_lbl)
        hs.addWidget(out)

        # parametri del blocco selezionato
        side = Card()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 12, 14, 12)
        self.blk_title = h2("")
        sv.addWidget(self.blk_title)
        self.blk_note = dim("")
        self.blk_note.setWordWrap(True)
        sv.addWidget(self.blk_note)
        self.stack = QStackedWidget()
        self.pages: dict[str, int] = {}
        for k in BLOCKS:
            self.pages[k] = self.stack.addWidget(self._page(k))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.stack)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sv.addWidget(scroll, 1)
        row = QHBoxLayout()
        self.btn_read = QPushButton("Rileggi dalla FPGA")
        self.btn_read.setProperty("flat", True)
        self.btn_read.clicked.connect(self.read_from_board)
        self.btn_apply = QPushButton("  Applica alla FPGA")
        self.btn_apply.setProperty("primary", True)
        self.btn_apply.setIcon(icon("export", P.on_accent, 18))
        self.btn_apply.clicked.connect(self.apply)
        row.addWidget(self.btn_read)
        row.addStretch(1)
        row.addWidget(self.btn_apply)
        sv.addLayout(row)
        side.setMinimumWidth(470)
        hs.addWidget(side)
        hs.setStretchFactor(0, 1)
        hs.setSizes([960, 480])
        self._select("ad")
        self._view_changed()

    # widget di supporto
    def _dspin(self, lo, hi, dec, step, suffix, attr, scale=1.0) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(dec)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        s.valueChanged.connect(lambda v: self._set(attr, v * scale))
        self._binds.append((s, attr, scale))
        return s

    def _ispin(self, lo, hi, suffix, attr) -> QSpinBox:
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setSuffix(suffix)
        s.setKeyboardTracking(False)
        s.valueChanged.connect(lambda v: self._set(attr, int(v)))
        self._binds.append((s, attr, None))
        return s

    def _combo(self, items, attr, values=None) -> QComboBox:
        c = QComboBox()
        c.addItems(list(items))
        vals = list(values) if values is not None else list(range(len(items)))
        c.currentIndexChanged.connect(lambda i: self._set(attr, vals[i]) if 0 <= i < len(vals) else None)
        self._binds.append((c, attr, vals))
        return c

    def _check(self, text, attr) -> QCheckBox:
        c = QCheckBox(text)
        c.toggled.connect(lambda v: self._set(attr, bool(v)))
        self._binds.append((c, attr, "bool"))
        return c

    def _page(self, k: str) -> QWidget:
        if not hasattr(self, "_binds"):
            self._binds = []
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 6, 0, 6)
        if k == "ad":
            f.addRow("LO RX", self._dspin(E.LO_MIN / 1e6, E.LO_MAX / 1e6, 6, 0.1, " MHz", "lo_hz", 1e6))
            f.addRow("Guadagno", self._ispin(-3, 71, " dB", "gain_db"))
            f.addRow("", self._check("AGC (lento)", "agc"))
            b1 = QPushButton("Inizializza AD9363")
            b1.clicked.connect(self._ad_init)
            b2 = QPushButton("Taratura LVDS")
            b2.clicked.connect(self._tune)
            f.addRow(b1)
            f.addRow(b2)
            self.ad_lbl = dim("")
            f.addRow(self.ad_lbl)
        elif k == "lvds":
            self.lvds_lbl = dim("")
            f.addRow(self.lvds_lbl)
        elif k == "tx":
            f.addRow("Sorgente", self._combo(E.TX_SOURCES, "tx_src"))
            f.addRow("Frequenza tono", self._dspin(-15360, 15360, 3, 10, " kHz", "tone_hz", 1e3))
            f.addRow("Ampiezza", self._ispin(0, 2047, " / 2047", "tone_amp"))
            f.addRow(dim("Il tono esce dal DAC solo con l'AD9363 in FDD; con 'loopback RX' il TX ripete i "
                          "campioni ricevuti."))
        elif k == "nco":
            f.addRow("", self._check("DDC in funzione", "ddc_en"))
            f.addRow("Frequenza NCO", self._dspin(-15360, 15360, 3, 1, " kHz", "nco_hz", 1e3))
            f.addRow("Fase", self._dspin(0, 359.999, 3, 1, " °", "nco_deg"))
            f.addRow(dim("L'NCO a +f porta a 0 Hz il segnale a LO + f."))
        elif k == "cic":
            f.addRow("Decimazione R", self._ispin(1, 8192, "", "cic_r"))
            f.addRow("Guadagno 2^g", self._ispin(-8, 16, "", "cic_g"))
            self.cic_lbl = dim("")
            f.addRow(self.cic_lbl)
        elif k == "fir":
            f.addRow("Coefficienti", self._combo(E.FIR_PRESETS, "fir_preset"))
            g = QGridLayout()
            self.coef = []
            for i in range(15):
                s = QSpinBox()
                s.setRange(-131072, 131071)
                s.setKeyboardTracking(False)
                s.valueChanged.connect(lambda v, i=i: self._set_coef(i, v))
                g.addWidget(QLabel("h%d" % i), i // 3, 2 * (i % 3))
                g.addWidget(s, i // 3, 2 * (i % 3) + 1)
                self.coef.append(s)
            f.addRow(g)
            f.addRow(dim("Q2.16: 65536 = 1,0. FIR trasposto a 15 prese, guadagno in continua = somma/65536."))
            self.fir_lbl = dim("")
            f.addRow(self.fir_lbl)
        elif k == "hb":
            f.addRow("", self._check("Semibanda attivo (decima per 2)", "hb"))
            self.hb_lbl = dim("")
            f.addRow(self.hb_lbl)
        elif k == "rtr":
            srcs = [i for i in range(len(E.SOURCES)) if i != 2]      # 2: era RX CH2
            f.addRow("Cattura ←", self._combo([E.SOURCES[i] for i in srcs], "src_cap", srcs))
            f.addRow("FFT ←", self._combo([E.SOURCES[i] for i in srcs], "src_fft", srcs))
            f.addRow("Streaming ←", self._combo([E.SOURCES[i] for i in srcs], "src_str", srcs))
        elif k == "cap":
            f.addRow("Campioni", self._ispin(1, 8192, "", "cap_len"))
            f.addRow(dim("Sorgente scelta nel router. 'Cattura' sotto il grafico legge la memoria e la mostra."))
        elif k == "fft":
            f.addRow("Punti N", self._combo([str(1 << n) for n in range(6, 14)], "log2n", list(range(6, 14))))
            f.addRow("Finestra", self._combo(E.WINDOWS, "window"))
            f.addRow("Beta Kaiser", self._dspin(0, 30, 1, 0.5, "", "kaiser_beta"))
            f.addRow("", self._check("IFFT", "inverse"))
            f.addRow("Scala d'uscita", self._ispin(0, 15, "  (diviso 2^n)", "out_shift"))
            self.fft_lbl = dim("")
            f.addRow(self.fft_lbl)
        elif k == "tr":
            f.addRow("Rivelatore", self._combo(E.TRACE_MODES, "tr_mode"))
            f.addRow("Media K", self._ispin(1, 65535, "", "tr_k"))
            f.addRow("", self._check("Ferma dopo K blocchi", "tr_stop"))
            self.tr_lbl = dim("")
            f.addRow(self.tr_lbl)
            b = QPushButton("Riparti traccia")
            b.clicked.connect(self._restart_trace)
            f.addRow(b)
        elif k == "str":
            f.addRow("Tracce", self._ispin(0, 65535, "  (1 ogni M, 0 = auto)", "st_tr_decim"))
            f.addRow("Formato I/Q", self._combo(E.STREAM_FMT, "st_fmt"))
            f.addRow("Scorrimento", self._ispin(0, 23, "", "st_shift"))
            f.addRow("Pacchetto", self._combo(["%d B" % (8 << n) for n in range(6, 11)], "st_log2w", list(range(6, 11))))
            f.addRow(dim("Lo spettro qui sotto usa lo streaming delle sole tracce. Il flusso I/Q verso il PC si "
                          "prova con 'py lsdr_net.py stream'."))
        elif k == "pc":
            self.pc_lbl = dim("")
            f.addRow(self.pc_lbl)
        return w

    # --- modello ------------------------------------------------------------------------------------
    def _set(self, attr: str, v) -> None:
        if getattr(self, "_loading", False):
            return
        setattr(self.c, attr, v)
        if attr == "fir_preset" and v in (0, 1):
            self.c.fir_coef = E.COEF_PASS if v == 0 else E.COEF_COMP
            self._load_widgets()
        if attr in ("window", "log2n", "kaiser_beta"):
            self.cg, self.enbw = E.window_q(self.c.window, 1 << self.c.log2n, self.c.kaiser_beta)[1:]
        self.dirty = True
        self._refresh_all()

    def _set_coef(self, i: int, v: int) -> None:
        if getattr(self, "_loading", False):
            return
        coef = list(self.c.fir_coef)
        coef[i] = int(v)
        self.c.fir_coef = tuple(coef)
        self.c.fir_preset = 1 if self.c.fir_coef == E.COEF_COMP else 0 if self.c.fir_coef == E.COEF_PASS else 2
        self._loading = True
        for w, attr, vals in self._binds:
            if attr == "fir_preset":
                w.setCurrentIndex(self.c.fir_preset)
        self._loading = False
        self.dirty = True
        self._refresh_all()

    def _load_widgets(self) -> None:
        self._loading = True
        for w, attr, conv in self._binds:
            v = getattr(self.c, attr)
            if isinstance(w, QDoubleSpinBox):
                w.setValue(v / conv)
            elif isinstance(w, QSpinBox):
                w.setValue(int(v))
            elif isinstance(w, QComboBox):
                if v in conv:
                    w.setCurrentIndex(conv.index(v))
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(v))
        for s, v in zip(self.coef, self.c.fir_coef):
            s.setValue(int(v))
        self._loading = False

    def _select(self, k: str) -> None:
        self.diag.sel = k
        self.diag.update()
        self.stack.setCurrentIndex(self.pages[k])
        self.blk_title.setText(BLOCKS[k][3])
        notes = {
            "ad": "Transceiver in 1R1T (RX1, TX1, FDD): LO, guadagno, campionamento fisso a 30,72 MS/s.",
            "lvds": "Interfaccia dati DDR con l'AD9363 (sola lettura).",
            "tx": "Cosa trasmette il PL verso il DAC dell'AD9363.",
            "nco": "Oscillatore numerico a 32 bit e mixer complesso (prima conversione della DDC).",
            "cic": "Decimatore a 5 stadi, R da 1 a 8192.",
            "fir": "Compensazione della caduta del CIC, 15 prese ricaricabili.",
            "hb": "Filtro semibanda a 47 prese, decima per 2.",
            "rtr": "Ogni destinazione sceglie da quale punto della catena prendere i campioni.",
            "cap": "Memoria di cattura da 8192 campioni I/Q a 24 bit.",
            "fft": "FFT/IFFT a flusso continuo, 64–8192 punti, finestra caricata dal PC.",
            "tr": "Rivelatori e medie dopo l'FFT (VBW): live, max/min hold, media di potenza o logaritmica.",
            "str": "Pacchetti verso la DDR e da li' al PC via UDP, senza copie.",
            "pc": "Collegamento Ethernet gigabit.",
        }
        txt = notes.get(k, "")
        e = self._page_of(k)
        if e is not None:
            if e["kind"] == "registri":
                txt += "\nPagina %s a 0x%05X, versione %d, CAPS 0x%08X." % (e["tag"], e["offset"], e["version"], e["caps"])
            else:
                txt += "\nMemoria %s a 0x%05X, %d KB." % (e["tag"], e["offset"], e["size"] >> 10)
        elif self.pl_map and k in BLOCK_PAGE:
            txt += "\nBlocco assente nel PL caricato."
        self.blk_note.setText(txt)

    def _page_of(self, k: str) -> dict | None:
        tag = BLOCK_PAGE.get(k)
        return next((e for e in self.pl_map if e["tag"] == tag), None) if tag else None

    # --- testi del diagramma ------------------------------------------------------------------------
    def _refresh_all(self) -> None:
        c, st = self.c, self.st
        fs_c = E.FS_AD / max(1, c.cic_r)
        fs_o = fs_c / 2 if c.hb else fs_c
        coef_sum = sum(c.fir_coef) / 65536
        lines = {
            "ad": ["LO %s" % E.fmt_hz(c.lo_hz), ("AGC" if c.agc else "%d dB" % c.gain_db) + " · 30,72 MS/s",
                   ("RSSI %.1f dB · %.1f °C" % (self.ad.get("rssi_db", (0, 0))[0], self.ad.get("temp_c", 0))
                    if self.ad.get("ready") else "non inizializzato")],
            "lvds": ["DATA_CLK %.3f MHz" % (st.dclk_khz / 1e3), "campioni " + ("OK" if st.samples else "assenti")],
            "tx": [E.TX_SOURCES[c.tx_src] + (" %s" % E.fmt_hz(c.tone_hz) if c.tx_src == 1 else "")],
            "nco": [E.fmt_hz(c.nco_hz), "" if c.ddc_en else "DDC ferma"],
            "cic": ["R = %d, 2^%d" % (c.cic_r, c.cic_g), "→ %s" % E.fmt_hz(fs_c).replace("Hz", "S/s")],
            "fir": [E.FIR_PRESETS[c.fir_preset], "DC %.4f" % coef_sum],
            "hb": [("attivo → %s" % E.fmt_hz(fs_o).replace("Hz", "S/s")) if c.hb else "escluso"],
            "rtr": ["cattura ← %s    FFT ← %s    streaming ← %s" %
                    (E.SOURCES[c.src_cap], E.SOURCES[c.src_fft], E.SOURCES[c.src_str])],
            "cap": ["%d campioni" % c.cap_len, E.SOURCES[c.src_cap]],
            "fft": ["N %d · %s%s" % (1 << c.log2n, E.WINDOWS[c.window].split()[0], " · IFFT" if c.inverse else ""),
                    "RBW %s" % E.fmt_hz(self.enbw * E.fs_at(c, c.src_fft) / (1 << c.log2n))],
            "tr": ["%s · K %d" % (E.TRACE_MODES[c.tr_mode], c.tr_k), "n = %d%s" % (st.tr_n, " (fermo)" if st.tr_done else "")],
            "str": ["tracce 1/%d" % E.chain_trace_decim(c), "pacchetti %d, persi %d" % (st.str_pkts, st.str_drop)],
            "pc": ["UDP 50000 / 50001", "attivo" if self.spec_on else ""],
        }
        flags = {
            "lvds": "err" if st.frame_err or not st.dclk_khz else "ok",
            "cic": "err" if st.ovf_cic else "", "fir": "err" if st.ovf_fir else "", "hb": "err" if st.ovf_hb else "",
            "fft": "err" if st.fft_sat else ("ok" if st.fft_run else ""),
            "nco": "" if c.ddc_en else "off", "cic_": "",
        }
        if not c.ddc_en:
            for k in ("cic", "fir", "hb"):
                flags[k] = "off"
        if not c.hb:
            flags["hb"] = "off"
        vers = {}
        if self.pl_map:
            dsp = self._page_of("nco")
            for k in BLOCK_PAGE:
                e = self._page_of(k)
                if e is None:
                    flags[k] = "off"
                    lines[k] = ["assente nel PL"]
                elif e["kind"] == "registri":
                    vers[k] = "v%d" % e["version"]
            if dsp is not None and not (dsp["caps"] >> 8) & 1:            # CAPS DSP [8]: semibanda presente
                flags["hb"] = "off"
                lines["hb"] = ["assente nel PL"]
        self.diag.set_info(lines, flags, vers)
        # note sulle pagine
        if hasattr(self, "cic_lbl"):
            sh, cc = E.cic_params(c.cic_r, c.cic_g)
            self.cic_lbl.setText("Uscita %s · SH %d · C %d" % (E.fmt_hz(fs_c).replace("Hz", "S/s"), sh, cc))
            self.hb_lbl.setText("Uscita della DDC: %s, banda utile ±%s" %
                                (E.fmt_hz(fs_o).replace("Hz", "S/s"), E.fmt_hz(0.4 * fs_o)))
            fsf = E.fs_at(c, c.src_fft)
            self.fft_lbl.setText("Ingresso %s · RBW %s · ENBW %.3f bin · CG %.2f dB · %.1f blocchi/s" %
                                 (E.fmt_hz(fsf).replace("Hz", "S/s"), E.fmt_hz(self.enbw * fsf / (1 << c.log2n)),
                                  self.enbw, 20 * math.log10(self.cg), fsf / (1 << c.log2n)))
            fb = fsf / (1 << c.log2n)
            self.tr_lbl.setText("VBW ≈ %s (K = %d a %.1f blocchi/s)" %
                                (E.fmt_hz(fb / (2 * math.pi * max(1, c.tr_k))), c.tr_k, fb))
            self.fir_lbl.setText("Guadagno in continua %.4f (%.2f dB)" %
                                 (coef_sum, 20 * math.log10(abs(coef_sum)) if coef_sum else -999))
            self.lvds_lbl.setText("DATA_CLK %.3f MHz\nCampioni: %s\nErrori di trama: %s" %
                                  (st.dclk_khz / 1e3, "presenti" if st.samples else "assenti",
                                   "sì" if st.frame_err else "no"))
            txt = "Comandi su UDP 50000, streaming da UDP 50001.\nSpettro: %s" % ("in corso" if self.spec_on else "fermo")
            if self.fw_info:
                txt += "\n\nFirmware %s, PL %s" % (self.fw_info.get("fw", "?"), self.fw_info.get("pl_version", "?"))
            if self.pl_map:
                txt += "\nMappa dei blocchi:"
                for e in self.pl_map:
                    if e["kind"] == "registri":
                        txt += "\n  0x%05X  %s  v%d  CAPS 0x%08X" % (e["offset"], e["tag"], e["version"], e["caps"])
                    else:
                        txt += "\n  0x%05X  %s  memoria %d KB" % (e["offset"], e["tag"], e["size"] >> 10)
            elif self.fw_info:
                txt += "\nMappa dei blocchi non disponibile (firmware < 0.15 o PL < 0.4)."
            self.pc_lbl.setText(txt)
            self.pc_lbl.setStyleSheet("font-family: %s;" % MONO_FAMILY)
            if self.ad.get("ready"):
                self.ad_lbl.setText("LO reale %s · fs %s\nRSSI %.2f dB · temperatura %.1f °C" %
                                    (E.fmt_hz(self.ad["rx_lo_hz"]), E.fmt_hz(self.ad["rx_fs_hz"]).replace("Hz", "S/s"),
                                     self.ad["rssi_db"][0], self.ad["temp_c"]))
        self.state_lbl.setText("modifiche da applicare" if self.dirty else "")
        self.state_lbl.setStyleSheet("color: %s;" % P.accent if self.dirty else "")

    # --- scheda ---------------------------------------------------------------------------------------
    def _sdr(self):
        if self.host.sdr is None:
            self.host.on_connect()
        return self.host.sdr

    def on_shown(self) -> None:
        if self.host.sdr is not None:
            self.read_from_board()
            self.timer.start()

    def on_hidden(self) -> None:
        self.timer.stop()

    def read_from_board(self) -> None:
        sdr = self._sdr()
        if sdr is None:
            return
        try:
            self.c = E.read_chain(sdr, self.c)
            self.cg, self.enbw = E.window_q(self.c.window, 1 << self.c.log2n, self.c.kaiser_beta)[1:]
            self.ad = sdr.ad_status()
            self.lo_actual = self.ad.get("rx_lo_hz", self.c.lo_hz)
            self.st = E.read_status(sdr)
            self.fw_info = sdr.info()
            self.pl_map = sdr.pl_map()
        except Exception as e:  # noqa: BLE001
            self.host.statusBar().showMessage("Lettura non riuscita: %s" % e)
            return
        self._load_widgets()
        self._select(self.diag.sel)
        self.dirty = False
        self._refresh_all()
        self.timer.start()
        self.host.statusBar().showMessage("Configurazione letta dalla FPGA")

    def _poll_status(self) -> None:
        sdr = self.host.sdr
        if sdr is None or self._busy:
            return
        try:
            self.st = E.read_status(sdr)
            if time.perf_counter() - self._t_ad > 3.0:
                self.ad = sdr.ad_status()
                self._t_ad = time.perf_counter()
        except Exception:  # noqa: BLE001
            return
        self._refresh_all()

    def apply(self) -> None:
        sdr = self._sdr()
        if sdr is None:
            return
        self.host.stop_analyzer()
        was_on = self.spec_on
        self._stop_spectrum()
        self._busy = True
        try:
            if not sdr.ad_status()["ready"]:
                E.Analyzer(sdr).prepare(log=self.host.statusBar().showMessage)
            self.cg, self.enbw = E.apply_chain(sdr, self.c)
            self.ad = sdr.ad_status()
            self.lo_actual = self.ad["rx_lo_hz"]
        except Exception as e:  # noqa: BLE001
            self.host.statusBar().showMessage("Errore: %s" % e)
            self.host.warn("Configurazione non applicata:\n%s" % e)
            return
        finally:
            self._busy = False
        self.dirty = False
        self._refresh_all()
        self.host.statusBar().showMessage("Configurazione applicata alla FPGA")
        if was_on:
            self._start_spectrum()

    def _ad_init(self) -> None:
        sdr = self._sdr()
        if sdr is None:
            return
        self.host.stop_analyzer()
        self._stop_spectrum()
        try:
            sdr.ad_init()
            E.Analyzer(sdr).prepare(log=self.host.statusBar().showMessage, force_tune=True)
            self.read_from_board()
        except Exception as e:  # noqa: BLE001
            self.host.warn("Inizializzazione non riuscita:\n%s" % e)

    def _tune(self) -> None:
        sdr = self._sdr()
        if sdr is None:
            return
        try:
            self.host.stop_analyzer()
            self._stop_spectrum()
            sdr.tune()
            if sdr.ad_status().get("fdd"):
                sdr.tune(tx=True)
            sdr.wr(E.ADIF_BASE + E.ADIF_CLEAR, 1)
            self.host.statusBar().showMessage("Taratura LVDS RX e TX eseguita (mappe nella console della scheda)")
        except Exception as e:  # noqa: BLE001
            self.host.warn("Taratura non riuscita:\n%s" % e)

    def _restart_trace(self) -> None:
        sdr = self._sdr()
        if sdr is not None:
            try:
                E.restart_trace(sdr, self.c)
            except Exception as e:  # noqa: BLE001
                self.host.statusBar().showMessage("Errore: %s" % e)

    # --- uscita -----------------------------------------------------------------------------------------
    def _view_changed(self, *_) -> None:
        if self.view.currentIndex() == 0:
            self.plot.setLabel("bottom", "Frequenza", units="Hz")
            self.plot.setLabel("left", "Livello", units="dBFS")
            self.plot.getAxis("left").enableAutoSIPrefix(False)
            self.cur[1].setData([], [])
        else:
            self.plot.setLabel("bottom", "Campione", units="")
            self.plot.setLabel("left", "Ampiezza", units="LSB 24 bit")
            self.plot.getAxis("left").enableAutoSIPrefix(False)

    def toggle_spectrum(self) -> None:
        if self.spec_on:
            self._stop_spectrum()
        else:
            if self.dirty:
                self.apply()
                if self.dirty:
                    return
            self._start_spectrum()

    def _start_spectrum(self) -> None:
        from lsdr_sa import TraceWorker
        sdr = self._sdr()
        if sdr is None:
            return
        self.host.stop_analyzer()
        self.view.setCurrentIndex(0)
        try:
            self.rx = StreamRx(trace_decim=E.chain_trace_decim(self.c), decode=True)
            sdr.stream_start(self.rx.port, src=self.c.src_str or 6, fmt=self.c.st_fmt, shift=self.c.st_shift,
                             log2w=self.c.st_log2w, iq=False, trace_decim=E.chain_trace_decim(self.c))
        except Exception as e:  # noqa: BLE001
            self.host.warn("Avvio dello spettro non riuscito:\n%s" % e)
            if self.rx:
                self.rx.close()
                self.rx = None
            return
        self.spec_on = True
        self.worker = TraceWorker(self.rx)
        self.worker.trace.connect(self._on_trace)
        self.worker.stats.connect(self._on_stats)
        self.worker.start()
        self.btn_spec.setText("  Ferma spettro")
        self.btn_spec.setIcon(icon("stop"))
        self.plot.enableAutoRange()
        self._autorange_once = True
        self._refresh_all()

    def _stop_spectrum(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.worker = None
        if self.rx is not None:
            self.rx.close()
            self.rx = None
        if self.spec_on and self.host.sdr is not None:
            try:
                self.host.sdr.stream_stop()
            except Exception:  # noqa: BLE001
                pass
        self.spec_on = False
        self.btn_spec.setText("  Avvia spettro")
        self.btn_spec.setIcon(icon("play"))

    def _on_trace(self, raw, blk: int, n: int) -> None:
        c = self.c
        if len(raw) != (1 << c.log2n) or self.view.currentIndex() != 0:
            return
        db = np.fft.fftshift(raw.astype(np.float32) / 256.0 - E.chain_ref_db(c, self.cg))
        fs = E.fs_at(c, c.src_fft)
        f0 = E.center_at(c, c.src_fft, self.lo_actual)
        nn = len(db)
        f = f0 + (np.arange(nn) - nn // 2) * fs / nn
        self.cur[0].setData(f, db)
        if getattr(self, "_autorange_once", False):
            self.plot.setXRange(f[0], f[-1], padding=0)
            pk, fl = float(np.max(db)), float(np.median(db))
            self.plot.setYRange(fl - 15, pk + 10, padding=0)
            self.plot.disableAutoRange()
            self._autorange_once = False
        i = int(np.argmax(db))
        self.out_lbl.setText("Picco %s  %.2f dBFS   ·   mediana %.1f dBFS   ·   blocco %d, n %d" %
                             (E.fmt_hz(f[i]), db[i], float(np.median(db)), blk, n))

    def _on_stats(self, st: dict) -> None:
        if "rate" in st:
            self.host.stat_lbl.setText("sinottico: %.1f tracce/s   datagrammi persi %d   tracce perse nel PL %d " %
                                       (st["rate"], st["lost"], st["lost_pl"]))

    def do_capture(self) -> None:
        sdr = self._sdr()
        if sdr is None:
            return
        if self.dirty:
            self.apply()
            if self.dirty:
                return
        if self.c.src_cap == 0:
            self.host.warn("Scegli nel router da quale punto della catena prende i campioni la cattura.")
            self._select("rtr")
            return
        try:
            x = E.capture(sdr, self.c.src_cap, self.c.cap_len)
        except Exception as e:  # noqa: BLE001
            self.host.warn("Cattura non riuscita:\n%s" % e)
            return
        self.view.setCurrentIndex(1)
        t = np.arange(len(x))
        self.cur[0].setData(t, x.real)
        self.cur[1].setData(t, x.imag)
        self.plot.enableAutoRange()
        rms = float(np.sqrt(np.mean(np.abs(x) ** 2))) if len(x) else 0.0
        dbfs = 20 * math.log10(rms / 8388608.0) if rms > 0 else -999
        self.out_lbl.setText("Cattura %d campioni da '%s' a %s: I arancione, Q ciano · DC I %.1f Q %.1f · RMS %.1f "
                             "(%.1f dBFS) · picco %.0f" %
                             (len(x), E.SOURCES[self.c.src_cap], E.fmt_hz(E.fs_at(self.c, self.c.src_cap)).replace("Hz", "S/s"),
                              x.real.mean(), x.imag.mean(), rms, dbfs, float(np.max(np.abs(x)))))

    def shutdown_stream(self) -> None:
        self._stop_spectrum()

    def shutdown(self) -> None:
        self.timer.stop()
        self._stop_spectrum()
