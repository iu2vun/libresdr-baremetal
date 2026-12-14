"""Prove del modello del pannello FIR (FirModel, senza finestra): combinazioni di parametri, risposta, rifiuto dei
valori non validi, scrittura/lettura con una scheda finta."""
import sys

import numpy as np

import fir_design as FD
from fir_panel import FirModel

ok = True


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


print("1) progetto con i valori di partenza")
m = FirModel(30.72e6)
m.design()
a = m.ana
chk("attenuazione banda oscura > 70 dB", a["fir_stop_att_db"] > 70, "(%.1f)" % a["fir_stop_att_db"])
chk("ondulazione FIR < 0,05 dB", a["fir_pass_ripple_db"] < 0.05, "(%.4f)" % a["fir_pass_ripple_db"])
chk("guadagno in continua 0 dB", abs(a["dc_gain_db"]) < 1e-3)
f, fir, cic, hb, tot = m.response()
chk("risposta: 1500 punti finiti", len(f) == 1500 and np.isfinite(tot).all())
chk("a 0 Hz il totale e' 0 dB", abs(tot[0]) < 0.05, "(%.3f)" % tot[0])

print("2) metodi, R e semibanda")
for meth in ("remez", "firls", "kaiser"):
    for R, hbon in ((1, True), (4, True), (8, False)):
        m = FirModel(38.4e6)
        m.method, m.R, m.hb = meth, R, hbon
        fs = m.fs_fir
        m.fpass, m.fstop = 0.15 * fs, 0.3 * fs
        try:
            m.design()
            f, fir, cic, hb, tot = m.response(400)
            chk("%s R=%d hb=%s" % (meth, R, hbon), np.isfinite(tot).all() and m.ana["fir_stop_att_db"] > 40,
                "(att %.1f dB)" % m.ana["fir_stop_att_db"])
        except Exception as e:  # noqa: BLE001
            chk("%s R=%d hb=%s" % (meth, R, hbon), False, str(e))

print("3) parametri non validi")
m = FirModel(30.72e6)
m.fpass, m.fstop = 10e6, 5e6
try:
    m.design()
    chk("fpass > fstop rifiutato", False)
except ValueError:
    chk("fpass > fstop rifiutato", True)

print("4) scrittura/lettura con scheda finta")


class FakeSdr:
    def __init__(self):
        self.mem = {}
        self.regs = {FD.REG_STATUS: 1}

    def wr_block(self, base, vals):
        for i, v in enumerate(vals):
            self.mem[base + 4 * i] = v

    def rd_block(self, base, n):
        return [self.mem[base + 4 * i] for i in range(n)]

    def wr(self, a, v):
        self.regs[a] = v

    def rd(self, a):
        return self.regs.get(a, 0)


m = FirModel(30.72e6)
m.design()
sdr = FakeSdr()
st = FD.apply_to_board(sdr, m.hq, True)
chk("scrittura verificata", st["verificato"] and st["in_funzione"])
back = FD.load_from_board(sdr)
chk("lettura identica", np.array_equal(back, m.hq))
m2 = FirModel(30.72e6)
m2.set_hq(back, "LETTI")
chk("analisi dei coefficienti letti", abs(m2.ana["fir_stop_att_db"] - m.ana["fir_stop_att_db"]) < 1e-9)

print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
