"""Tema Tornado HP 9845C per PySide6: schermo nero, gli 8 colori puri, testo a larghezza fissa, otto softkey in
video inverso, console a colori, riga di comando con cursore a trattino ed effetto CRT (sfocatura, alone,
scanline, vignettatura, angoli del tubo). Colori solo da COL; nessun grigio, sfumatura o trasparenza nei widget
(l'effetto CRT e' un overlay sopra tutto)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QPainter, QPainterPath,
                           QPalette, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import QApplication, QWidget

COL = {"black": "#000000", "white": "#FFFFFF", "yellow": "#FFFF00", "green": "#00FF00",
       "cyan": "#00FFFF", "red": "#FF0000", "blue": "#1010FF", "magenta": "#FF00FF"}
KIND_COLOR = {"info": COL["cyan"], "ok": COL["green"], "warn": COL["yellow"], "err": COL["red"], "cmd": COL["white"]}

_FAMILIES = ("VT323", "Consolas", "Lucida Console", "DejaVu Sans Mono", "Liberation Mono", "Courier New")


_FONTS_LOADED = False


def load_fonts() -> None:
    """Carica VT323 (OFL) incorporato in assets/fonts: il font Tornado non dipende da cio' che e' installato."""
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    _FONTS_LOADED = True
    import os
    import sys
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "assets", "fonts")
    if os.path.isdir(d):
        for n in sorted(os.listdir(d)):
            if n.lower().endswith((".ttf", ".otf")):
                QFontDatabase.addApplicationFont(os.path.join(d, n))


def screen_font(px: int = 17) -> QFont:
    load_fonts()
    have = set(QFontDatabase.families())
    fam = next((f for f in _FAMILIES if f in have), "monospace")
    f = QFont(fam)
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setFixedPitch(True)
    # VT323 ha il corpo piccolo: a parita' di px appare ~1,4 volte meno alto degli altri monospaziati
    f.setPixelSize(int(round(px * 1.4)) if fam == "VT323" else px)
    return f


def apply_hp_theme(app: QApplication, px: int = 17) -> None:
    app.setFont(screen_font(px))
    pal = QPalette()
    black, white = QColor(COL["black"]), QColor(COL["white"])
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.AlternateBase,
                 QPalette.ColorRole.Button, QPalette.ColorRole.ToolTipBase):
        pal.setColor(role, black)
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText,
                 QPalette.ColorRole.ToolTipText, QPalette.ColorRole.PlaceholderText):
        pal.setColor(role, white)
    pal.setColor(QPalette.ColorRole.Highlight, white)
    pal.setColor(QPalette.ColorRole.HighlightedText, black)
    app.setPalette(pal)
    app.setStyleSheet(
        "QWidget{background:#000000;color:#FFFFFF;}"
        "QMenu,QDialog,QMessageBox,QFileDialog{background:#000000;color:#FFFFFF;border:1px solid #FFFFFF;}"
        "QMenu::item:selected,QListView::item:selected,QTreeView::item:selected{background:#FFFFFF;color:#000000;}"
        "QPushButton{background:#000000;color:#FFFFFF;border:1px solid #FFFFFF;padding:2px 10px;}"
        "QPushButton:hover,QPushButton:pressed{background:#FFFFFF;color:#000000;}"
        "QLineEdit,QComboBox,QSpinBox{background:#000000;color:#FFFF00;border:1px solid #FFFFFF;}"
        "QToolTip{background:#000000;color:#FFFFFF;border:1px solid #FFFFFF;}"
        "QScrollBar{background:#000000;}QScrollBar::handle{background:#FFFFFF;}")


def _fm(w: QWidget) -> QFontMetrics:
    return QFontMetrics(w.font())


# ------------------------------------------------------------------ righe di testo -------------------------

class TextLines(QWidget):
    """Righe di testo a colori su fondo nero (intestazione, riga di informazioni, stato)."""

    def __init__(self, rows: int = 1, parent=None):
        super().__init__(parent)
        self._rows = rows
        self._lines: list[list[tuple[str, str]]] = [[] for _ in range(rows)]
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())
        self.setFixedHeight(rows * _fm(self).height() + 2)

    def set_line(self, row: int, parts: list[tuple[str, str]] | str, color: str = "white") -> None:
        """parts = [(testo, colore), ...] oppure una stringa con un solo colore."""
        if isinstance(parts, str):
            parts = [(parts, color)]
        # colore con prefisso '!' = video inverso (sfondo del colore, testo nero)
        self._lines[row] = [(t, ("!" + COL.get(c[1:], c[1:])) if c.startswith("!") else COL.get(c, c)) for t, c in parts]
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        fm = QFontMetrics(self.font())
        p.setFont(self.font())
        y = fm.ascent() + 1
        for line in self._lines:
            x = 4
            for text, col in line:
                w = fm.horizontalAdvance(text)
                if col.startswith("!"):
                    p.fillRect(x, y - fm.ascent(), w, fm.height(), QColor(col[1:]))
                    p.setPen(QColor(COL["black"]))
                else:
                    p.setPen(QColor(col))
                p.drawText(x, y, text)
                x += w
            y += fm.height()


class ConsoleView(QWidget):
    """Area testo con le ultime righe, ciascuna del colore del suo tipo (info ciano, ok verde, warn giallo,
    err rosso, cmd bianco)."""

    def __init__(self, rows: int = 4, parent=None):
        super().__init__(parent)
        self._rows = rows
        self._buf: list[tuple[str, str]] = []
        self.setFixedHeight(rows * _fm(self).height() + 2)

    def log(self, text: str, kind: str = "info") -> None:
        for line in str(text).splitlines() or [""]:
            self._buf.append((line, KIND_COLOR.get(kind, COL["white"])))
        del self._buf[:-200]
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        fm = QFontMetrics(self.font())
        p.setFont(self.font())
        y = fm.ascent() + 1
        for text, col in self._buf[-self._rows:]:
            p.setPen(QColor(col))
            p.drawText(4, y, fm.elidedText(text, Qt.TextElideMode.ElideRight, self.width() - 8))
            y += fm.height()


# ------------------------------------------------------------------ riga di comando ------------------------

class PromptLine(QWidget):
    """Riga di comando: '> ' e cursore a trattino lampeggiante. begin() apre l'immissione di un valore;
    Invio accetta, Esc annulla, frecce su/giu' emettono step(+1/-1)."""
    accepted = Signal(str)
    cancelled = Signal()
    step = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._label = ""
        self._text = ""
        self._hint = ""
        self._active = False
        self._blink = True
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(_fm(self).height() + 4)
        t = QTimer(self)
        t.timeout.connect(self._tick)
        t.start(500)

    @property
    def active(self) -> bool:
        return self._active

    def set_hint(self, text: str) -> None:
        self._hint = text
        self.update()

    def begin(self, label: str, initial: str = "") -> None:
        self._label, self._text, self._active = label, initial, True
        self.setFocus()
        self.update()

    def end(self) -> None:
        self._active = False
        self.update()

    def _tick(self):
        self._blink = not self._blink
        self.update()

    def keyPressEvent(self, e):  # noqa: N802
        if not self._active:
            e.ignore()
            return
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            txt = self._text
            self.end()
            self.accepted.emit(txt)
        elif k == Qt.Key.Key_Escape:
            self.end()
            self.cancelled.emit()
        elif k == Qt.Key.Key_Backspace:
            self._text = self._text[:-1]
        elif k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step.emit(1 if k == Qt.Key.Key_Up else -1)
        elif e.text() and e.text().isprintable():
            self._text += e.text()
        else:
            e.ignore()
            return
        self.update()

    def set_text(self, text: str) -> None:
        self._text = text
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        fm = QFontMetrics(self.font())
        p.setFont(self.font())
        y = fm.ascent() + 2
        if self._active:
            s = "%s> " % self._label
            p.setPen(QColor(COL["white"]))
            p.drawText(4, y, s)
            x = 4 + fm.horizontalAdvance(s)
            p.setPen(QColor(COL["yellow"]))
            p.drawText(x, y, self._text)
            x += fm.horizontalAdvance(self._text)
            if self._blink:
                p.fillRect(x + 1, y + 1, fm.horizontalAdvance("M"), 2, QColor(COL["yellow"]))
        else:
            p.setPen(QColor(COL["white"]))
            p.drawText(4, y, "> ")
            p.setPen(QColor(COL["cyan"]))
            p.drawText(4 + fm.horizontalAdvance("> "), y, self._hint)
            if self._blink:
                p.fillRect(4 + fm.horizontalAdvance("> " + self._hint) + 1, y + 1, fm.horizontalAdvance("M"), 2,
                           QColor(COL["white"]))


# ------------------------------------------------------------------ softkey --------------------------------

@dataclass
class Key:
    label: object = ""                    # str oppure callable -> str
    action: Callable | None = None
    active: Callable | None = None        # callable -> bool: tasto in evidenza (giallo)

    def text(self) -> str:
        return str(self.label() if callable(self.label) else self.label)

    def is_active(self) -> bool:
        return bool(self.active()) if self.active else False


class SoftKeyBar(QWidget):
    """Otto tasti in video inverso (F1-F8). Un tasto senza etichetta e' nero. set_keys() cambia il menu."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._keys: list[Key] = [Key() for _ in range(8)]
        self._down = -1
        self.setFixedHeight(int(_fm(self).height() * 1.7))
        self.setMouseTracking(True)

    def set_keys(self, keys: list[Key]) -> None:
        self._keys = (list(keys) + [Key() for _ in range(8)])[:8]
        self.update()

    def trigger(self, i: int) -> None:
        k = self._keys[i]
        if k.text() and k.action:
            k.action()
        self.update()

    def _cell(self, i: int) -> QRectF:
        w = self.width() / 8.0
        return QRectF(i * w + 2, 2, w - 4, self.height() - 4)

    def mousePressEvent(self, e):  # noqa: N802
        i = int(e.position().x() // (self.width() / 8.0))
        if 0 <= i < 8:
            self._down = i
            self.update()

    def mouseReleaseEvent(self, e):  # noqa: N802
        i = int(e.position().x() // (self.width() / 8.0))
        d, self._down = self._down, -1
        if d == i and 0 <= i < 8:
            self.trigger(i)
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(COL["black"]))
        p.setFont(self.font())
        fm = QFontMetrics(self.font())
        for i, k in enumerate(self._keys):
            txt = k.text().upper()
            if not txt:
                continue
            r = self._cell(i)
            act, dn = k.is_active(), i == self._down
            bg = COL["yellow"] if act else COL["white"]
            fg = COL["black"]
            if dn:
                bg, fg = COL["black"], COL["white"]
                p.setPen(QPen(QColor(COL["white"]), 1))
                p.setBrush(QColor(bg))
                p.drawRect(r)
            else:
                p.fillRect(r, QColor(bg))
            p.setPen(QColor(fg))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, fm.elidedText(txt, Qt.TextElideMode.ElideRight, int(r.width() - 4)))


class Separator(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(2)

    def paintEvent(self, _e):  # noqa: N802
        QPainter(self).fillRect(self.rect(), QColor(COL["white"]))


# ------------------------------------------------------------------ effetto CRT ----------------------------

@dataclass
class CrtSettings:
    enabled: bool = True
    blur: float = 0.5
    glow: float = 0.9
    scan: float = 0.0
    corner: float = 0.5


class CrtOverlay(QWidget):
    """Overlay trasparente al mouse sopra il widget bersaglio: copia sfocata (messa a fuoco morbida), alone sulle
    parti luminose (somma di una copia molto sfocata), scanline, vignettatura e angoli arrotondati. La copia si
    rifa' circa 8 volte al secondo; durante la cattura l'overlay non disegna se' stesso."""

    def __init__(self, target: QWidget, settings: CrtSettings | None = None):
        super().__init__(target)
        self.cfg = settings or CrtSettings()
        self._target = target
        self._busy = False
        self._soft: QPixmap | None = None
        self._halo: QPixmap | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        target.installEventFilter(self)
        self.setGeometry(target.rect())
        self.raise_()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(250)

    def eventFilter(self, obj, ev):  # noqa: N802
        if obj is self._target and ev.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.setGeometry(self._target.rect())
            self.raise_()
        return False

    def refresh(self) -> None:
        c = self.cfg
        if not c.enabled or not self.isVisible() or (c.blur <= 0 and c.glow <= 0):
            if self._soft or self._halo:
                self._soft = self._halo = None
                self.update()
            return
        self._busy = True
        try:
            pm = self._target.grab()
        finally:
            self._busy = False
        w, h = pm.width(), pm.height()
        sm = Qt.TransformationMode.SmoothTransformation
        ig = Qt.AspectRatioMode.IgnoreAspectRatio
        half = pm.scaled(max(w // 2, 1), max(h // 2, 1), ig, sm)
        self._soft = half.scaled(w, h, ig, sm) if c.blur > 0 else None
        if c.glow > 0:
            small = half.scaled(max(w // 8, 1), max(h // 8, 1), ig, sm)
            self._halo = small.scaled(w, h, ig, sm)
        else:
            self._halo = None
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        c = self.cfg
        if self._busy or not c.enabled:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()
        if self._soft is not None:
            p.setOpacity(min(1.0, c.blur) * 0.55)
            p.drawPixmap(0, 0, self._soft)
        if self._halo is not None:
            p.setOpacity(min(1.0, c.glow) * 0.45)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            p.drawPixmap(0, 0, self._halo)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.setOpacity(1.0)
        if c.scan > 0:
            col = QColor(0, 0, 0, int(255 * min(1.0, c.scan) * 0.5))
            for y in range(1, r.height(), 3):
                p.fillRect(0, y, r.width(), 1, col)
        if c.corner > 0:
            g = QRadialGradient(QPointF(r.center()), max(r.width(), r.height()) * 0.72)
            g.setColorAt(0.55, QColor(0, 0, 0, 0))
            g.setColorAt(1.0, QColor(0, 0, 0, int(200 * min(1.0, c.corner))))
            p.fillRect(r, g)
            rad = 6 + 34 * min(1.0, c.corner)
            path = QPainterPath()
            path.addRect(QRectF(r))
            inner = QPainterPath()
            inner.addRoundedRect(QRectF(r), rad, rad)
            p.fillPath(path.subtracted(inner), QColor(COL["black"]))
