"""Prova dell'app unica con sorgenti simulate: apre e chiude ogni modulo piu' volte, F12 compreso, controlla che non
restino moduli, sorgenti o thread di acquisizione."""
import sys
import threading
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import hp9845 as H
import pyqtgraph as pg
import tornado_sdr as T

app = QApplication(sys.argv[:1])
H.apply_hp_theme(app)
pg.setConfigOptions(antialias=False, background="k", foreground="w")
w = T.Host("0.0.0.0", True, True)
w.resize(1400, 860)
w.show()
w.activateWindow()
ok = True


def wait(ms):
    QTest.qWait(ms)


base = threading.active_count()
for rnd in range(2):
    for name, label, _ in T.MODULES:
        w.open(name)
        wait(1200)
        good = w.cur is not None and w.cur_name == name and w.stack.currentWidget() is w.box
        QTest.keyClick(w, Qt.Key_F9)
        wait(200)
        good = good and w.stack.currentWidget() is w.rf
        QTest.keyClick(w, Qt.Key_F9)
        wait(200)
        good = good and w.stack.currentWidget() is w.box
        QTest.keyClick(w, Qt.Key_F12)
        wait(300)
        good = good and w.cur is None and w.stack.currentWidget() is w.home and not w.srcs and w.stack.count() == 2
        print("  [%s] %s (giro %d)" % ("OK " if good else "KO ", label, rnd + 1))
        ok &= good
wait(500)

# pannello RF con una scheda finta: comandi inoltrati e impostazioni del modulo coerenti
import threading as _t
import rf_panel as RFP


class FakeSdr:
    def __init__(self):
        self.calls, self.st = [], {"gc_mode": (2, 2), "rx_gain_db": (30, 30), "rx_bw_hz": 18000000, "rx_lo_hz": 433920000,
                                   "rx_fs_hz": 30720000, "tx_lo_hz": 2450000000, "tx_atten_mdb": (10000, 10000),
                                   "rssi_db": (-60.0, -60.0), "temp_c": 41.0}

    def ad_status(self):
        return dict(self.st)

    def set_rx_bw(self, hz):
        self.calls.append(("bw", hz)); self.st["rx_bw_hz"] = hz

    def set_gc_mode(self, ch, m):
        self.calls.append(("mode", ch, m)); self.st["gc_mode"] = (m, m)

    def set_rx_gain(self, ch, db):
        self.calls.append(("gain", ch, db)); self.st["rx_gain_db"] = (db, db)


class FakeSrc:
    agc_mode = 2

    def __init__(self):
        self.sdr, self._l = FakeSdr(), _t.Lock()

    def _c(self, fn, *a):
        with self._l:
            return fn(*a)

    def set_gain(self, agc, db):
        if agc:
            self._c(self.sdr.set_gc_mode, 0, self.agc_mode)
        else:
            self._c(self.sdr.set_gc_mode, 0, 0); self._c(self.sdr.set_rx_gain, 0, db)

    def flush(self, t=0.0):
        pass


class FakeRx:
    rxgain = None

    def __init__(self, src):
        self.src = src

    def _apply_rxgain(self):
        self.src.set_gain(self.rxgain is None, int(self.rxgain or 0))


src = FakeSrc()
m = FakeRx(src)
pg_ = RFP.RfPage(lambda: None)
pg_.bind("rx", m, src)
pg_._set_bw("5")
pg_._cycle_bw()
pg_._set_gain("40")
pg_._bump(+5)
pg_._bump(+100)
c1 = src.sdr.calls
ok1 = (("bw", 5000000) in c1 and ("bw", 10000000) in c1 and ("gain", 0, 40) in c1 and ("gain", 0, 45) in c1
       and ("gain", 0, 73) in c1 and m.rxgain == 73)
pg_._cycle_mode()
ok1 = ok1 and m.rxgain is None and src.sdr.st["gc_mode"][0] == 2 or ok1 and src.sdr.st["gc_mode"][0] in (1, 2, 3)
pg_._set_bw("99")
ok1 = ok1 and src.sdr.st["rx_bw_hz"] == 28000000
print("  [%s] pannello RF: banda, preset, guadagno, limiti, AGC" % ("OK " if ok1 else "KO "), src.sdr.calls[-6:])
ok &= bool(ok1)
extra = threading.active_count() - base
print("  [%s] thread rimasti: %d" % ("OK " if extra <= 1 else "KO ", extra))
ok &= extra <= 1
w.close()
print("ESITO:", "TUTTO OK" if ok else "ERRORI")
sys.exit(0 if ok else 1)
