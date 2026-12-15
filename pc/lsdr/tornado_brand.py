"""Marchio Tornado Laboratori per TornadoSDR: icona (fulmine), logo e splash screen, stile HP 9845C.

Il logo e' quello reale (assets/logo_tornado.png), ricolorato in giallo puro; l'icona resta l'originale."""
from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

import os
import sys

ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")
YELLOW = "#FFFF00"
BLACK = "#000000"
HAVE_LOGO = os.path.exists(os.path.join(ASSETS, "logo_ufficiale.png"))


def _tinted(name: str, color: str, width: int) -> QPixmap:
    """Logo Tornado reale, ricolorato in un colore puro HP 9845C (la luminosita' del PNG diventa la maschera)."""
    img = QImage(os.path.join(ASSETS, name)).convertToFormat(QImage.Format_Grayscale8)
    mask = img.copy()
    pm = QPixmap(img.size())
    pm.fill(QColor(BLACK))
    p = QPainter(pm)
    col = QImage(img.size(), QImage.Format_ARGB32)
    col.fill(QColor(color))
    col.setAlphaChannel(mask)
    p.drawImage(0, 0, col)
    p.end()
    # taglia i margini neri
    bb = img.scaled(160, 160, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    xs = [x for x in range(160) for y in range(160) if (bb.pixel(x, y) & 0xFF) > 60]
    ys = [y for x in range(160) for y in range(160) if (bb.pixel(x, y) & 0xFF) > 60]
    if xs:
        sx, sy = img.width() / 160.0, img.height() / 160.0
        r = (int(min(xs) * sx), int(min(ys) * sy), int((max(xs) + 1) * sx), int((max(ys) + 1) * sy))
        pm = pm.copy(r[0], r[1], r[2] - r[0], r[3] - r[1])
    return pm.scaledToWidth(width, Qt.SmoothTransformation)


def app_icon() -> QIcon:
    """Icona dell'app: fulmine giallo del logo ufficiale Tornado."""
    p = os.path.join(ASSETS, "icon_fulmine.png")
    return QIcon(p) if os.path.exists(p) else QIcon()


def logo_pixmap(width: int = 360, fg: str = YELLOW) -> QPixmap:
    """Logo ufficiale Tornado (fulmine giallo, TORNADO e LABORATORI bianchi su nero), senza ricolorazione."""
    if not HAVE_LOGO:
        pm = QPixmap(width, int(width * 0.8))
        pm.fill(QColor(BLACK))
        return pm
    return QPixmap(os.path.join(ASSETS, "logo_ufficiale.png")).scaledToWidth(width, Qt.SmoothTransformation)


STAGES = ((0.0, "AVVIO TORNADOSDR..."), (0.2, "CARICAMENTO INTERFACCIA..."), (0.45, "COLLEGAMENTO ALLA SCHEDA..."),
          (0.7, "PREPARAZIONE DEMODULATORI..."), (0.92, "PRONTO"))


class SplashScreen(QWidget):
    """Splash Tornado: logo reale, nome del programma, barra di avvio negli 8 colori puri HP 9845C."""
    W, H = 640, 520

    def __init__(self, version: str = ""):
        super().__init__(None, Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setFixedSize(self.W, self.H)
        self._version = version
        self._p = 0.0
        self._msg = STAGES[0][1]
        self._logo = logo_pixmap(300)
        from hp9845 import CrtOverlay, CrtSettings
        self._crt = CrtOverlay(self, CrtSettings())
        scr = QGuiApplication.primaryScreen().availableGeometry()
        self.move(scr.center().x() - self.W // 2, scr.center().y() - self.H // 2)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        lw = self._logo.width()
        p.drawPixmap((self.W - lw) // 2, 24, self._logo)
        y = 24 + self._logo.height() + 10
        f = QFont(self.font())
        f.setPointSizeF(26)
        p.setFont(f)
        p.setPen(QColor("#FFFF00"))
        p.drawText(QRectF(0, y, self.W, 44), Qt.AlignCenter, "TORNADOSDR")
        f.setPointSizeF(11)
        p.setFont(f)
        p.setPen(QColor("#00FFFF"))
        p.drawText(QRectF(0, y + 44, self.W, 24), Qt.AlignCenter,
                   "RICEVITORE SDR   -   V%s   -   TORNADO LABORATORI" % self._version)
        bx, bw, by = 60, self.W - 120, self.H - 50
        p.setPen(QPen(QColor("#1010FF"), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(bx, by, bw, 10))
        p.fillRect(QRectF(bx + 1, by + 1, (bw - 2) * self._p, 9), QColor("#FFFF00"))
        f.setPointSizeF(10)
        p.setFont(f)
        p.setPen(QColor("#00FF00"))
        p.drawText(QRectF(bx, by + 14, bw, 20), Qt.AlignLeft | Qt.AlignVCenter, self._msg)
        p.drawText(QRectF(bx, by + 14, bw, 20), Qt.AlignRight | Qt.AlignVCenter, "%d%%" % int(self._p * 100))
        p.end()

    def set_progress(self, frac: float, msg: str | None = None):
        self._p = max(0.0, min(1.0, frac))
        if msg:
            self._msg = msg
        self.repaint()
        QApplication.processEvents()

    def run_to(self, frac: float, seconds: float):
        """Porta la barra a `frac` in `seconds`, aggiornando i messaggi."""
        t0, p0 = time.monotonic(), self._p
        while True:
            t = (time.monotonic() - t0) / max(seconds, 1e-3)
            if t >= 1.0:
                break
            f = p0 + (frac - p0) * t
            msg = [m for s, m in STAGES if f >= s][-1]
            self.set_progress(f, msg)
            time.sleep(0.02)
        self.set_progress(frac, [m for s, m in STAGES if frac >= s][-1])
