"""Sinottico della catena RX TornadoSDR (PL 0.6): ADC -> CIC -> FIR 127 prese -> semibanda -> flusso UDP.
Legge i registri della scheda (2 volte al secondo), mostra valori, frequenze di campionamento, saturazioni e il
punto di prelievo dello streaming. Comandi: abilita, semibanda, R del CIC (calcola scorrimento e costante), APPLY.
Si apre da lsdr_sa.py (SISTEMA, F7) oppure da solo:  py lsdr_syn.py [--sim] [--ip 192.168.50.2]"""
from __future__ import annotations

import sys
import time

import numpy as np
import pyqtgraph as pg  # noqa: F401  (impostazioni grafiche comuni)
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

import fir_design as FD
import hp9845 as H
import sa_core as S
from hp9845 import COL, Key

DSP = 0x2000
R_CAPS, R_CTRL, R_APPLY, R_STATUS = DSP + 0x008, DSP + 0x00C, DSP + 0x010, DSP + 0x014
R_RM1, R_SH, R_C = DSP + 0x028, DSP + 0x02C, DSP + 0x030
R_DST_STREAM = 0x3000 + 0x40 + 4 * 2
NST = 5
SRC_NAMES = {0: "NESSUNA", 1: "RX GREZZO", 4: "USCITA CIC", 5: "USCITA FIR", 6: "USCITA FINALE"}
R_MAX = 4096


def cic_cfg(R: int, g: int = 0) -> tuple[int, int, int]:
    """(R-1, scorrimento, costante) come nelle prove del PL (check_dsp_ddc.py): guadagno del CIC R^5 riportato a 1."""
    Gt = R ** NST
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    return R - 1, ceil_l - g, min(((1 << (ceil_l + 17)) + Gt // 2) // Gt, (1 << 18) - 1)


class FakeRegs:
    """Registri simulati per provare il sinottico senza scheda."""

    def __init__(self):
        self.r = {R_CAPS: (NST << 24) | (12 << 16) | 0x500 | 127, R_CTRL: 3, R_STATUS: 1, R_RM1: 3, R_SH: 10,
                  R_C: 0, R_DST_STREAM: 5}
        self.r[R_RM1], self.r[R_SH], self.r[R_C] = cic_cfg(4)
        self.coef = [0] * 64
        self.coef[63] = 65536

    def rd(self, a):
        return self.r.get(a, 0)

    def wr(self, a, v):
        if a == R_APPLY:
            self.r[R_STATUS] = (self.r[R_STATUS] & ~2) | (1 if self.r[R_CTRL] & 1 else 0)
        else:
            self.r[a] = v

    def rd_block(self, base, n):
        return list(self.coef[:n])

    def wr_block(self, base, vals):
        self.coef[:len(vals)] = list(vals)


class Chain(QWidget):
    """Disegno del sinottico."""

    def __init__(self):
        super().__init__()
        self.d: dict = {}
        self.setMinimumHeight(300)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        d = self.d
        if not d:
            return
        fm = QFontMetrics(self.font())
        p.setFont(self.font())
        W, Hh = self.width(), self.height()
        n, gap, mx = 5, 46, 10
        bw = (W - 2 * mx - gap * (n - 1)) / n
        lh = fm.height()
        top = 34
        bh = lh * 9 + 16

        def txt(x, y, s, col="white"):
            p.setPen(QColor(COL[col]))
            p.drawText(int(x), int(y), s)

        def box(i, title, lines, sat=None, active=True):
            x = mx + i * (bw + gap)
            pen = QPen(QColor(COL["white"]), 2 if active else 1)
            if not active:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(x, top, bw, bh))
            p.fillRect(QRectF(x, top, bw, lh + 4), QColor(COL["white"] if active else COL["blue"]))
            p.setPen(QColor(COL["black"] if active else COL["white"]))
            p.drawText(QRectF(x, top, bw, lh + 4), Qt.AlignmentFlag.AlignCenter, title)
            y = top + lh * 2 + 6
            for s, col in lines:
                txt(x + 8, y, fm.elidedText(s, Qt.TextElideMode.ElideRight, int(bw - 12)), col)
                y += lh
            if sat is not None:
                txt(x + 8, top + bh - 8, "SATURAZIONE", "white")
                s, col = ("SI", "red") if sat else ("NO", "green")
                p.setPen(Qt.PenStyle.NoPen)
                if sat:
                    p.fillRect(QRectF(x + bw - 8 - fm.horizontalAdvance(" SI "), top + bh - 8 - fm.ascent(),
                                      fm.horizontalAdvance(" SI "), lh), QColor(COL["red"]))
                    txt(x + bw - 8 - fm.horizontalAdvance(" SI ") + fm.horizontalAdvance(" ") / 2, top + bh - 8, "SI", "black")
                else:
                    txt(x + bw - 8 - fm.horizontalAdvance("NO"), top + bh - 8, "NO", "green")
            return x

        def arrow(i, fs_txt, tap):
            x0 = mx + (i + 1) * bw + i * gap
            x1 = x0 + gap
            y = top + bh / 2
            p.setPen(QPen(QColor(COL["white"]), 2))
            p.drawLine(int(x0), int(y), int(x1) - 6, int(y))
            p.drawLine(int(x1) - 6, int(y) - 5, int(x1), int(y))
            p.drawLine(int(x1) - 6, int(y) + 5, int(x1), int(y))
            txt(x0 - 2, y - 8, fs_txt, "cyan")
            if tap is not None:
                on = d["tap"] == tap
                p.setPen(QPen(QColor(COL["magenta"] if on else COL["blue"]), 2))
                p.drawLine(int((x0 + x1) / 2), int(y), int((x0 + x1) / 2), int(top + bh + 28))
                txt((x0 + x1) / 2 - fm.horizontalAdvance("0") / 2, top + bh + 28 + lh, str(tap), "magenta" if on else "white")

        fs, R, hb = d["fs"], d["R"], d["hb"]
        f_cic = fs / R
        f_out = f_cic / (2 if hb else 1)
        en = d["en"]
        box(0, "ADC AD9363", [("12 BIT I/Q", "yellow"), ("X2048 -> 23 BIT", "yellow"), ("FS %.4f MS/S" % (fs / 1e6), "cyan"),
                              ("CENTRO = LO", "white")])
        box(1, "CIC %d STADI" % NST, [("R = %d" % R, "yellow"), ("SH = %d" % d["sh"], "yellow"), ("C = 0x%05X" % d["c"], "yellow"),
                                      ("FS OUT %.4f" % (f_cic / 1e6), "cyan"), ("GUAD R^%d = 1" % NST, "white")],
            sat=d["sat_cic"])
        box(2, "FIR 127 PRESE", [("64 COEFF Q2.16", "yellow"), ("GUAD DC %s" % d.get("dc", "?"), "yellow"),
                                 ("SOMMA|H| %s" % d.get("l1", "?"), "yellow"), ("FASE LINEARE", "white"),
                                 ("FS %.4f MS/S" % (f_cic / 1e6), "cyan")], sat=d["sat_fir"])
        box(3, "SEMIBANDA /2", [("47 PRESE FISSO", "yellow"), ("STATO " + ("ATTIVO" if hb else "ESCLUSO"), "green" if hb else "red"),
                                ("UTILE 0..0,2 FS", "white"), ("FS OUT %.4f" % (f_out / 1e6), "cyan")],
            sat=d["sat_hb"], active=hb)
        tap = d["tap"]
        ftap = {1: fs, 4: f_cic, 5: f_cic, 6: f_out}.get(tap, 0)
        box(4, "STREAMING UDP", [("TAP %d" % tap, "magenta"), (SRC_NAMES.get(tap, "?"), "yellow"), ("12+12 BIT PACCHETTI", "yellow"),
                                 ("FS %.4f MS/S" % (ftap / 1e6), "cyan"), ("%.1f MB/S" % (ftap * 3 / 1e6), "cyan")])
        arrow(0, "", 1)
        arrow(1, "", 4)
        arrow(2, "", 5)
        arrow(3, "", 6)
        # stato della catena
        y = top + bh + 28 + lh * 2 + 10
        txt(mx, y, "CATENA ", "white")
        x = mx + fm.horizontalAdvance("CATENA ")
        s = "IN FUNZIONE" if d["run"] else "FERMA"
        txt(x, y, s, "green" if d["run"] else "red")
        x += fm.horizontalAdvance(s + "   ")
        txt(x, y, "ABILITATA" if en else "NON ABILITATA (CTRL[0]=0)", "green" if en else "red")
        x += fm.horizontalAdvance("NON ABILITATA (CTRL[0]=0)   ")
        txt(x, y, "STATUS 0x%02X  CTRL 0x%02X" % (d["status"], d["ctrl"]), "cyan")
        txt(mx, y + lh + 2, "I NUMERI 1 4 5 6 SOTTO LE FRECCE SONO I PUNTI DI PRELIEVO DEL ROUTER; IL MAGENTA E' QUELLO INVIATO AL PC.", "white")


class SynWindow(QWidget):
    def __init__(self, src, label: str = ""):
        super().__init__()
        self.setWindowTitle("TORNADO LABORATORI - SINOTTICO CATENA TORNADOSDR")
        self.src, self.label = src, label
        self._regs = getattr(src, "sdr", None) or FakeRegs()
        self._sim = getattr(src, "sdr", None) is None
        self._cb = None
        self._coef = None
        self.header, self.chain = H.TextLines(1), Chain()
        self.console, self.prompt = H.ConsoleView(4), H.PromptLine()
        self.sep, self.keys, self.status = H.Separator(), H.SoftKeyBar(), H.TextLines(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        for w in (self.header, self.chain, self.console, self.prompt, self.sep, self.keys, self.status):
            lay.addWidget(w)
        lay.setStretch(1, 1)
        self._build_menus()
        self.prompt.accepted.connect(self._accepted)
        self.prompt.cancelled.connect(self._cancelled)
        for i in range(8):
            QShortcut(QKeySequence("F%d" % (i + 1)), self, activated=lambda i=i: self._key(i))
        QShortcut(QKeySequence("Esc"), self, activated=lambda: self._goto("main"))
        self.crt = H.CrtOverlay(self, H.CrtSettings())
        self.header.set_line(0, [(" TORNADO LABORATORI ", "!white"), ("  SINOTTICO DELLA CATENA RX  ", "white"), ("PL 0.6 / FW 0.19", "cyan")])
        self.prompt.set_hint("USA I SOFTKEY (F1-F8)")
        self._goto("main")
        self.reread_coef()
        self.poll()
        self._t = QTimer(self, interval=500, timeout=self.poll)
        self._t.start()

    # ---- registri ----
    def _c(self, fn, *a):
        return self.src._c(fn, *a) if hasattr(self.src, "_c") else fn(*a)

    def rd(self, a):
        return self._c(self._regs.rd, a)

    def wr(self, a, v):
        return self._c(self._regs.wr, a, v)

    def log(self, t, k="info"):
        self.console.log(t, k)

    def poll(self):
        if not self.isVisible() and getattr(self, "_t", None) is not None and self._t.isActive() and False:
            return
        try:
            ctrl, st = self.rd(R_CTRL), self.rd(R_STATUS)
            rm1, sh, c, tap = self.rd(R_RM1), self.rd(R_SH), self.rd(R_C), self.rd(R_DST_STREAM) & 0x1F
        except Exception as e:  # noqa: BLE001
            self.status.set_line(0, " ERRORE LETTURA REGISTRI: %s" % e, "red")
            return
        d = dict(fs=float(self.src.fs), R=rm1 + 1, sh=sh, c=c, ctrl=ctrl, status=st, en=bool(ctrl & 1), hb=bool(ctrl & 2),
                 run=bool(st & 1), sat_cic=bool(st & 4), sat_fir=bool(st & 8), sat_hb=bool(st & 16), tap=tap)
        if self._coef is not None:
            q = self._coef
            d["dc"] = "%.4f DB" % (20 * np.log10(max((2 * q[:-1].sum() + q[-1]) / FD.Q, 1e-9)))
            d["l1"] = "%.2f" % ((2 * np.abs(q[:-1]).sum() + abs(q[-1])) / FD.Q)
        self.chain.d = d
        self.chain.update()
        self.status.set_line(0, [(" SORGENTE ", "white"), (self.label or "-", "cyan"),
                                 ("  (REGISTRI SIMULATI)" if self._sim else "", "yellow"),
                                 ("   AGGIORNAMENTO 2 VOLTE AL SECONDO", "white")])

    def reread_coef(self):
        try:
            self._coef = np.array([FD._sx18(w) for w in self._c(self._regs.rd_block, FD.COEF_BASE, FD.NU)], dtype=np.int64)
        except Exception as e:  # noqa: BLE001
            self._coef = None
            self.log("LETTURA COEFFICIENTI FALLITA: %s" % e, "err")

    # ---- comandi ----
    def apply(self):
        self.wr(R_APPLY, 1)
        t0 = time.time()
        while self.rd(R_STATUS) & 2:
            if time.time() - t0 > 2.0:
                raise TimeoutError("APPLY non terminato")
            time.sleep(0.01)
        if hasattr(self.src, "flush"):
            self.src.flush(0.3)

    def _do(self, fn, ok_msg):
        try:
            fn()
            self.log(ok_msg, "ok")
        except Exception as e:  # noqa: BLE001
            self.log("ERRORE: %s" % e, "err")
        self.poll()

    def toggle_bit(self, bit, name):
        def f():
            v = self.rd(R_CTRL) ^ (1 << bit)
            self.wr(R_CTRL, v)
            self.apply()
        self._do(f, "%s CAMBIATO E APPLY ESEGUITO (la catena e' ripartita)" % name)

    def set_r(self, text):
        r = int(float(text))
        if not 1 <= r <= R_MAX:
            raise ValueError("R tra 1 e %d" % R_MAX)
        rm1, sh, c = cic_cfg(r)

        def f():
            self.wr(R_RM1, rm1)
            self.wr(R_SH, sh)
            self.wr(R_C, c)
            self.apply()
        self._do(f, "R=%d  SH=%d  C=0x%05X  APPLY ESEGUITO: RIPROGETTA IL FIR CON R=%d" % (r, sh, c, r))

    def clear_sat(self):
        self._do(self.apply, "APPLY ESEGUITO: SATURAZIONI AZZERATE")

    def open_fir(self):
        import fir_panel
        if getattr(self, "_fir", None) is None:
            self._fir = fir_panel.FirWindow(self.src, self.label)
            self._fir.resize(1280, 800)
        self._fir.show()
        self._fir.raise_()

    # ---- interfaccia ----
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

    def _build_menus(self):
        d = lambda: self.chain.d  # noqa: E731
        self.menus = {"main": [
            Key(lambda: "CATENA " + ("ON" if d().get("en") else "OFF"), lambda: self.toggle_bit(0, "ABILITAZIONE"),
                lambda: d().get("en")),
            Key(lambda: "SEMIBANDA " + ("ON" if d().get("hb") else "OFF"), lambda: self.toggle_bit(1, "SEMIBANDA"),
                lambda: d().get("hb")),
            Key(lambda: "R CIC %s" % d().get("R", "?"), lambda: self._ask("R CIC (1-%d)" % R_MAX, self.set_r)),
            Key("AZZERA SAT", self.clear_sat), Key("RILEGGI FIR", lambda: (self.reread_coef(), self.poll())),
            Key("PANNELLO FIR", self.open_fir), Key(), Key("CHIUDI", self.hide)]}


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
    w = SynWindow(src, label)
    if a.grab:
        w.resize(1280, 640)
        w.show()

        def fin():
            w.grab().save(a.grab)
            print("schermata salvata:", a.grab)
            app.quit()
        QTimer.singleShot(1200, fin)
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
