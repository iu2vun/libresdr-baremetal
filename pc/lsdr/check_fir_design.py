"""Prove di fir_design.py (nessuna scheda): progetto, quantizzazione, modello intero, scheda simulata.
    py check_fir_design.py"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fir_design as F  # noqa: E402

FS = 30.72e6
fails = 0


def check(cond, msg):
    global fails
    print("  [%s] %s" % ("OK " if cond else "KO!", msg))
    if not cond:
        fails += 1


rng = np.random.default_rng(7)

print("1. semibanda del PL")
q = F.hb_taps()
check(len(q) == 47 and np.array_equal(q, q[::-1]), "47 tap simmetrici")
check(abs(int(q.sum()) - 65536) <= 8, "somma %d (guadagno 1,0 entro 8/65536)" % q.sum())
check(abs(F.hb_amp([0.0], FS)[0] - 1) < 1e-3 and 20 * np.log10(abs(F.hb_amp([0.35 * FS], FS)[0])) < -70,
      "guadagno 1 in continua, < -70 dB a 0,35 fs")

print("2. CIC")
check(np.allclose(F.cic_mag([0.0, 1e6], FS, 1), 1.0), "R = 1: piatto")
check(abs(F.db(F.cic_mag([1.2e6], FS, 8)[0]) + 7.1) < 0.1, "R = 8 a 1,2 MHz: %.2f dB (atteso -7,1)" %
      F.db(F.cic_mag([1.2e6], FS, 8)[0]))

print("3. progetto e quantizzazione (R = 1, 0..4 MHz, arresto da 6 MHz)")
for m in F.METHODS:
    hu, info = F.design(FS, 1, 4e6, 6e6, m)
    hq = F.quantize(hu)
    a = F.analyze(hq, FS, 1, 4e6, 6e6, hb=False)
    check(int(2 * hq[:-1].sum() + hq[-1]) == 65536, "%-6s guadagno in continua esatto 65536" % m)
    check(a["fir_pass_ripple_db"] < 0.02 and a["fir_stop_att_db"] > 65,
          "%-6s ondulazione %.4f dB, arresto %.1f dB" % (m, a["fir_pass_ripple_db"], a["fir_stop_att_db"]))
    check(np.array_equal(hq, F.quantize(hq.astype(float) / 65536)), "%-6s quantize idempotente" % m)
    check(hq.min() >= F.CMIN and hq.max() <= F.CMAX, "%-6s coefficienti entro 18 bit" % m)
hq_ref = F.quantize(F.design(FS, 1, 4e6, 6e6, "remez")[0])
hu_f = F.design(FS, 1, 4e6, 6e6, "remez")[0]
fa = np.linspace(6e6, FS / 2, 2000)
att_f = -20 * np.log10(np.abs(F.fir_amp(hu_f, fa, FS, scale=1.0)).max())
att_q = F.analyze(hq_ref, FS, 1, 4e6, 6e6)["fir_stop_att_db"]
check(70 < att_q < 90, "pavimento di quantizzazione Q2.16 in banda oscura: %.1f dB (progetto reale %.1f dB)" % (att_q, att_f))
try:
    F.quantize(hu_f, gain_db=20.0)
    check(False, "guadagno +20 dB deve essere rifiutato")
except ValueError:
    check(True, "guadagno +20 dB fuori dal campo Q2.16: rifiutato")
try:
    F.design(FS, 1, 6e6, 4e6)
    check(False, "bande invertite devono essere rifiutate")
except ValueError:
    check(True, "bande invertite rifiutate")

print("4. modello intero contro la risposta analitica (misura con toni)")
worst = 0.0
for f in (0.5e6, 2e6, 3.8e6, 5.2e6, 6.5e6, 9e6):
    ana = F.db(F.fir_amp(hq_ref, [f], FS)[0])
    mis = F.tone_gain_db(hq_ref, f, FS)
    if ana > -55:
        worst = max(worst, abs(ana - mis))
check(worst < 0.01, "toni a 0,5..5,2 MHz: scarto massimo %.4f dB" % worst)
x = rng.integers(-F.IN_PEAK, F.IN_PEAK, 5000)
y, sat = F.fir_model(x, hq_ref)
ref = np.convolve(x.astype(float), F.full_taps(hq_ref) / 65536.0)[:len(x)]
check(np.max(np.abs(y - ref)) <= 0.5 + 1e-6 and not sat, "uscita intera = convoluzione reale entro 0,5 LSB (%.3f)" % np.max(np.abs(y - ref)))
imp = np.zeros(300, dtype=np.int64)
imp[0] = 1 << 20
y, _ = F.fir_model(imp, hq_ref)
check(np.array_equal(y[:127], np.rint(F.full_taps(hq_ref) * (1 << 20) / 65536.0).astype(np.int64)), "risposta all'impulso = prese")
pas = np.zeros(10, dtype=np.int64)
pas[0] = 1000
hpass = np.zeros(64, dtype=np.int64)
hpass[63] = 65536
y, _ = F.fir_model(np.r_[pas, np.zeros(200, dtype=np.int64)], hpass)
check(y[63] == 1000 and np.count_nonzero(y) == 1, "valori di reset (passante con ritardo 63)")

print("5. saturazione")
a = F.analyze(hq_ref, FS, 1, 4e6, 6e6)
check(not a["saturation_possible"], "R = 1, remez: somma |h| = %.3f < 2, nessuna saturazione possibile" % a["l1_gain"])
hbig, _ = F.design(FS, 8, 1.2e6, 1.7e6, "firls")
hqb = F.quantize(hbig)
ab = F.analyze(hqb, FS, 8, 1.2e6, 1.7e6)
check(ab["saturation_possible"] and ab["l1_gain"] > 2, "R = 8 con compensazione: somma |h| = %.2f > 2, segnalata" % ab["l1_gain"])
worst_in = (np.sign(F.full_taps(hqb))[::-1] * F.IN_PEAK).astype(np.int64)
y, sat = F.fir_model(worst_in, hqb)
check(sat and y.max() == F.OUT_MAX, "ingresso sfavorevole a fondo scala: il modello satura come previsto")
tone = np.rint(F.IN_PEAK * 0.9 * np.cos(2 * np.pi * 0.5e6 / (FS / 8) * np.arange(2000))).astype(np.int64)
check(not F.fir_model(tone, hqb)[1], "tono in banda al 90% del fondo scala: nessuna saturazione")

print("6. compensazione del CIC (R = 8, banda 0..1,2 MHz, fs_fir 3,84 MS/s)")
rip = {}
for m in ("firls", "kaiser"):
    r = {}
    for d in (False, True):
        hu, info = F.design(FS, 8, 1.2e6, 1.7e6, m, droop=d)
        r[d] = F.analyze(F.quantize(hu), FS, 8, 1.2e6, 1.7e6, hb=False)["chain_pass_ripple_db"]
    check(r[True] < 0.3 and r[False] > 3, "%-6s ondulazione della catena %.2f dB senza, %.3f dB con compensazione" % (m, r[False], r[True]))
hu, info = F.design(FS, 8, 1.2e6, 1.7e6, "remez", droop=True)
check(not info["droop"] and info["taps_effective"] < 127, "remez ignora la compensazione (usa %d prese effettive)" % info["taps_effective"])
check(len(F.quantize(hu)) == 64 and F.analyze(F.quantize(hu), FS, 8, 1.2e6, 1.7e6)["fir_stop_att_db"] > 60, "remez con meno prese: arresto > 60 dB")

print("7. file JSON")
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "fir.json")
    F.save_json(p, hq_ref, {"fs_in": FS, "R": 1, "method": "remez"})
    q2, meta = F.load_json(p)
    check(np.array_equal(q2, hq_ref) and meta["method"] == "remez", "salva e rilegge")
    open(p, "w").write('{"tipo": "altro"}')
    try:
        F.load_json(p)
        check(False, "file non valido deve essere rifiutato")
    except ValueError:
        check(True, "file non valido rifiutato")


class FakeBoard:
    """Scheda simulata: pagina DSP con 64 coefficienti a 18 bit, APPLY che resta occupato per 3 letture."""

    def __init__(self, corrupt=False):
        self.m = {F.COEF_BASE + 4 * k: 0 for k in range(64)}
        self.busy = 0
        self.corrupt = corrupt
        self.applied = 0

    def wr_block(self, addr, words):
        for i, w in enumerate(words):
            v = w & 0x3FFFF
            if self.corrupt and addr + 4 * i == F.COEF_BASE + 40:
                v ^= 1
            self.m[addr + 4 * i] = v

    def rd_block(self, addr, n):
        out = []
        for i in range(n):
            v = self.m[addr + 4 * i]
            out.append((v - (1 << 18) if v & 0x20000 else v) & 0xFFFFFFFF)
        return out

    def wr(self, addr, val):
        if addr == F.REG_APPLY and val & 1:
            self.busy, self.applied = 3, self.applied + 1

    def rd(self, addr):
        if addr == F.REG_STATUS:
            if self.busy:
                self.busy -= 1
                return 2
            return 1
        return 0


print("8. caricamento sulla scheda (simulata)")
fb = FakeBoard()
st = F.apply_to_board(fb, hq_ref)
check(st["verificato"] and st["in_funzione"] and fb.applied == 1, "scrittura, verifica, APPLY e attesa del termine")
check(np.array_equal(F.load_from_board(fb), hq_ref), "rilettura identica (negativi compresi)")
fb = FakeBoard()
F.apply_to_board(fb, hq_ref, apply=False)
check(fb.applied == 0, "apply=False: nessun APPLY")
try:
    F.apply_to_board(FakeBoard(corrupt=True), hq_ref)
    check(False, "verifica fallita non rilevata")
except IOError:
    check(True, "scrittura errata rilevata dalla rilettura")
try:
    F.apply_to_board(FakeBoard(), np.zeros(10, dtype=np.int64))
    check(False, "lunghezza errata non rilevata")
except ValueError:
    check(True, "lunghezza errata rifiutata")

print("9. interfaccia con lsdr_net")
import lsdr_net  # noqa: E402
check(hasattr(lsdr_net, "LibreSDR"), "lsdr_net.LibreSDR esiste (usata da apply e read)")
for fn in ("rd", "wr", "rd_block", "wr_block"):
    check(callable(getattr(lsdr_net.LibreSDR, fn, None)), "LibreSDR.%s" % fn)

print("10. riga di comando")
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "f.json")
    check(F._main(["design", "--fs", str(FS), "--R", "1", "--fp", "4e6", "--fstop", "6e6", "--out", p]) == 0, "design --out")
    check(F._main(["show", p, "--fs", str(FS), "--R", "1", "--fp", "4e6", "--fstop", "6e6"]) == 0, "show")

print("\nESITO:", "TUTTO OK" if fails == 0 else "%d PROVE FALLITE" % fails)
sys.exit(1 if fails else 0)
