"""Screenshot per il manuale (docs/img/NN_nome.png, 1500x900): app unica con sorgenti SIMULATE, finestra offscreen.
Uso (dalla cartella pc/lsdr):  set QT_QPA_PLATFORM=offscreen  &  py tools/make_screenshots.py"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import hp9845 as H
import tornado_sdr as T

OUT = os.path.join(ROOT, "docs", "img")
os.makedirs(OUT, exist_ok=True)
app = QApplication(sys.argv[:1])
H.apply_hp_theme(app)
pg.setConfigOptions(antialias=False, background="k", foreground="w")
w = T.Host("0.0.0.0", True, True)
w.resize(1500, 900)
w.show()
w.activateWindow()


def shot(name):
    w.grab().save(os.path.join(OUT, name + ".png"))
    print("salvata", name)


QTest.qWait(1500)
shot("01_menu")
for n, fname in (("rx", "02_ricevitore"), ("sa", "04_analizzatore"), ("wifi", "05_wifi"), ("fir", "06_fir"),
                 ("syn", "07_sinottico"), ("tx", "08_trasmettitore")):
    w.open(n)
    QTest.qWait(24000 if n == "wifi" else 2600)
    if n == "tx":
        c = w.cur
        c.set_mode("nfm")
        c.transmit()
        QTest.qWait(1800)
    if n == "rx":
        QTest.keyClick(w, Qt.Key_F9)
        QTest.qWait(700)
        shot("03_pannello_rf")
        QTest.keyClick(w, Qt.Key_F9)
        QTest.qWait(400)
    shot(fname)
    QTest.keyClick(w, Qt.Key_F12)
    QTest.qWait(500)
