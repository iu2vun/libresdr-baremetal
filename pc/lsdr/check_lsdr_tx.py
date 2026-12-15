"""Prova del modulo TRASMETTITORE (lsdr_tx.py): scheda simulata e scheda finta con il vero TxDdr. Controlla tutti i segnali,
i limiti di sicurezza (LO, attenuazione, ampiezza), lo spegnimento (TX OFF e chiusura) e il file I/Q."""
import os
import struct
import sys
import tempfile
from types import SimpleNamespace

import numpy as np
import pyqtgraph as pg
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import hp9845 as H
import sa_core as S
import tx_ddr as X
import tx_engine as T
import lsdr_tx as L

app = QApplication(sys.argv[:1])
H.apply_hp_theme(app)
pg.setConfigOptions(antialias=False, background="k", foreground="w")
ok_all = True


def chk(name, ok, extra=""):
    global ok_all
    ok_all &= bool(ok)
    print("  [%s] %s %s" % ("OK " if ok else "KO ", name, extra))


def idle(w, ms=6000):
    t = 0
    while (w.busy or w.polling) and t < ms:
        QTest.qWait(30)
        t += 30
    QTest.qWait(60)


def raises(fn, *a):
    try:
        fn(*a)
    except ValueError:
        return True
    return False


# ---------------------------------------------------------------- scheda simulata
print("scheda simulata")
w = L.TxWindow(S.SimSource(), "SIMULATA")
w.resize(1400, 760)
w.show()
idle(w)
chk("all'apertura il TX e' spento e l'attenuazione e' al massimo", not w.on and w.sdr.att == 89750 and not w.sdr.running)
for m in L.SIGNALS:
    if m == "file":
        continue
    w.set_mode(m)
    w.transmit()
    idle(w)
    good = w.on and w.sdr.running and w.sdr.att == 40000 and abs(w.sdr.lo - 433.92e6) < 1 and w.t.active and w.t.bytes >= 3840
    chk("segnale %-10s acceso, ATT 40 dB, LO 433,92" % L.SIGNALS[m], good, "(%d byte)" % w.t.bytes)
w.tx_off()
idle(w)
chk("TX OFF: DUC e DMA fermi, attenuazione al massimo", not w.on and not w.sdr.running and not w.t.active and w.sdr.att == 89750)

print("limiti di sicurezza")
chk("LO sotto 70 MHz rifiutato", raises(w.set_lo, "10"))
chk("LO sopra 6000 MHz rifiutato", raises(w.set_lo, "6001"))
chk("attenuazione 5 dB senza '!' rifiutata", raises(w.set_atten, "5"))
chk("attenuazione oltre 89,75 rifiutata", raises(w.set_atten, "100"))
w.set_atten("5!")
chk("attenuazione 5! accettata", w.cfg["atten"] == 5.0)
w.set_atten("40,1")
chk("attenuazione arrotondata a 0,25 dB", w.cfg["atten"] == 40.0, "(%g)" % w.cfg["atten"])
chk("ampiezza +5 dBFS rifiutata", raises(w.set_amp, "5"))
chk("offset oltre fs/2 rifiutato", (lambda: (w.cfg.update(khz=600.0), w.set_mode("cw"), w.transmit(), idle(w), not w.on)[-1])())
w.cfg["khz"] = 100.0
chk("parametri: BAUD fuori campo rifiutato", raises(w._param("baud", 50.0, 100000.0, "BAUD"), "10"))

print("modifiche con TX acceso")
w.set_mode("nfm")
w.transmit()
idle(w)
w.set_lo("434,02")
idle(w)
w.set_atten("30")
idle(w)
chk("LO e attenuazione cambiati al volo", abs(w.sdr.lo - 434.02e6) < 1 and w.sdr.att == 30000 and w.on)
w.set_amp("-12")
idle(w)
chk("ampiezza -12 dBFS: ritrasmette senza spegnere", w.on and w.cfg["amp"] == -12.0)

print("file I/Q")
chk("file inesistente rifiutato", raises(w.set_file, "/nonexistent.cf32"))
p = os.path.join(tempfile.gettempdir(), "tx_test.cf32")
(0.5 * np.exp(2j * np.pi * 0.05 * np.arange(4096))).astype(np.complex64).tofile(p)
w.set_file(p)
idle(w)
chk("file: acceso con il segnale FILE", w.cfg["mode"] == "file" and w.on and w.t.bytes == 4096 * 4, "(%d byte)" % w.t.bytes)
open(p, "wb").write(b"\x00" * 16)
chk("file troppo corto rifiutato", raises(L.make_iq, dict(L.DEFAULTS, mode="file", path=p), 960e3))

print("schermata")
w.set_mode("nfm")
w.transmit()
idle(w)
QTest.qWait(400)
w.grab().save("/tmp/shot_tx.png")
w.close()
chk("chiusura: TX spento e attenuazione al massimo", not w.sdr.running and w.sdr.att == 89750)

# ---------------------------------------------------------------- scheda finta con il vero TxDdr
print("scheda finta con TxDdr reale")


class Board:
    def __init__(self):
        self.regs, self.pkts, self.bytes, self.addr = {}, 0, 0, ("fake", 0)
        self.lo, self.att = 0, 89750
        self.calls = []

    def rd(self, a):
        if a == T.TXD + T.TX_STATUS:
            return 1 if self.regs.get(T.TXD + T.TX_CTRL, 0) & 1 else 0
        return self.regs.get(a, 0)

    def wr(self, a, v):
        self.regs[a] = v & 0xFFFFFFFF

    def wr_block(self, a, words):
        for i, v in enumerate(words):
            self.wr(a + 4 * i, v)

    def call(self, cmd, addr=0, count=0, payload=b"", **kw):
        ctrl = self.regs.get(T.TXD + X.DMA_CTRL, 0)
        return struct.pack("<12I", self.pkts, self.bytes, 0, 0, 0, 0, 0, self.regs.get(T.TXD + X.DMA_PROD, 0), 0,
                           1 if ctrl & 1 else 0, ctrl, 0)

    def dg(self, d):
        magic, typ, _f, seq, off, _r = struct.unpack_from("<HBBIII", d)
        if typ == X.T_WRITE:
            self.bytes += len(d) - X.HDR
        self.pkts += 1

    def ad_status(self):
        return {"ready": 1, "fdd": 1, "tx_lo_hz": self.lo, "tx_atten_mdb": (self.att, self.att), "tx_bw_hz": 18000000,
                "tx_fs_hz": 30720000, "temp_c": 40.0}

    def set_tx_lo(self, hz):
        self.lo = hz

    def set_tx_atten(self, ch, mdb):
        self.att = mdb

    def close(self):
        pass


b = Board()
src = SimpleNamespace(sdr=b, _c=lambda fn, *a: fn(*a), close=lambda: None, fs=30.72e6)
w2 = L.TxWindow(src, "FINTA", ddr=X.TxDdr(b, send=b.dg))
w2.show()
idle(w2)
w2.set_mode("cw")
w2.transmit()
idle(w2)
chk("CW: DMA in modo ciclico con 960 campioni", b.regs[T.TXD + X.DMA_CTRL] == 3 and b.regs[T.TXD + X.DMA_LEN] == 3840,
    "(ctrl %d len %d)" % (b.regs[T.TXD + X.DMA_CTRL], b.regs[T.TXD + X.DMA_LEN]))
chk("sorgente DUC = DDR e DUC abilitata", (b.regs[T.TXD + T.TX_CTRL] >> 4) & 15 == 2 and b.regs[T.TXD + T.TX_CTRL] & 1)
chk("LO e attenuazione scritti nella scheda", b.lo == 433920000 and b.att == 40000 and w2.on)
w2.set_mode("qpsk")
w2.transmit()
idle(w2)
chk("QPSK: caricati i campioni (multipli di 32)", b.regs[T.TXD + X.DMA_LEN] % 128 == 0 and b.regs[T.TXD + X.DMA_LEN] > 3840,
    "(%d byte)" % b.regs[T.TXD + X.DMA_LEN])
w2.tx_off()
idle(w2)
chk("TX OFF: DMA e DUC fermi, sorgente ADIF scollegata, ATT 89,75", b.regs[T.TXD + X.DMA_CTRL] == 0 and not b.regs[T.TXD + T.TX_CTRL] & 1
    and b.att == 89750 and not w2.on)
w2.set_mode("am")
w2.transmit()
idle(w2)
w2.close()
chk("chiusura finestra: tutto spento", b.regs[T.TXD + X.DMA_CTRL] == 0 and b.att == 89750)

print("\nTUTTO OK" if ok_all else "\nCI SONO PROVE FALLITE")
sys.exit(0 if ok_all else 1)
