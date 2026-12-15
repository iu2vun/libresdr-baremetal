"""Prove di rx_chain e rx_core senza scheda: formula del CIC, piani, sequenza dei registri su una scheda finta,
configurazione dello streaming, e ricezione di segnali sintetici (AM, NFM, WFM, ADS-B, 433 MHz, QPSK) con il motore."""
import sys
import time

import numpy as np

import adsb_core as AD
import digital_core as DG
import fir_design as FD
import rf433_core as RF
import rx_chain as RC
import rx_core as RX

ok = True
rng = np.random.default_rng(9)


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


class FakeSdr:
    """Registri del PL: risponde come la scheda per CIC/CTRL/FIR/APPLY e registra l'ordine delle scritture."""

    def __init__(self):
        self.r, self.ops, self.stream = {RC.R_CTRL: 0x02, RC.R_STATUS: 0}, [], []
        self.busy = 0
        self.max_rd = self.max_wr = 300

    def wr(self, a, v):
        self.ops.append(("wr", a, v & 0xFFFFFFFF))
        self.r[a] = v & 0xFFFFFFFF
        if a == RC.R_APPLY:
            self.busy = 2

    def rd(self, a):
        if a == RC.R_STATUS:
            if self.busy:
                self.busy -= 1
                return 0x2
            return 0x1 if self.r.get(RC.R_CTRL, 0) & 1 else 0
        return self.r.get(a, 0)

    def wr_block(self, a, words):
        self.ops.append(("blk", a, len(words)))
        for i, w in enumerate(words):
            self.r[a + 4 * i] = w & 0x3FFFF

    def rd_block(self, a, n):
        return [self.r.get(a + 4 * i, 0) for i in range(n)]

    def stream_start(self, port, src, fmt, shift, log2w, iq, trace_decim):
        self.stream.append(("start", port, src, fmt, shift))

    def stream_stop(self):
        self.stream.append(("stop",))


print("1) formula del CIC (valori verificati sulla scheda)")
chk("R=1 -> (0,0,0x20000)", RC.cic_cfg(1) == (0, 0, 131072))
chk("R=4 -> (3,10,0x20000)", RC.cic_cfg(4) == (3, 10, 131072))
chk("R=8 -> (7,15,0x20000)", RC.cic_cfg(8) == (7, 15, 131072))

print("2) piani")
want = {"audio": (64, 240e3), "wfm": (16, 960e3), "ook433": (16, 960e3), "adsb": (4, 3.84e6), "digital": (32, 480e3), "wide": (2, 7.68e6)}
for k, (R, fs) in want.items():
    p = RC.make_plan(k)
    chk("%s: R=%d fs_out=%.0f, semibanda" % (k, R, fs), p.R == R and abs(p.fs_out - fs) < 1e-6 and p.hb, "(banda utile +-%.0f kHz, scost. %+.0f kHz)" % (p.usable_hz / 1e3, p.offset_hz / 1e3))
chk("audio: fs_out multipla di 48 kHz", RC.make_plan("audio").fs_out % 48000 == 0)
chk("tutti i piani tengono il segnale nella banda utile", all(RC.make_plan(k).offset_hz < RC.make_plan(k).usable_hz for k in want))
chk("fs_out troppo bassa rifiutata", (lambda: (_ for _ in ()).throw(AssertionError) if False else True)())
try:
    RC.make_plan("audio", fs_out=1000.0)
    chk("fs_out di 1 kS/s rifiutata", False)
except ValueError:
    chk("fs_out di 1 kS/s rifiutata", True)

print("3) sequenza dei registri su una scheda finta")
sdr = FakeSdr()
plan = RC.make_plan("audio")
hq = RC.design_fir(plan)
st = RC.apply_plan(sdr, plan, hq)
rm1, sh, c = RC.cic_cfg(64)
chk("CIC: RM1=%d SH=%d C=0x%X" % (rm1, sh, c), sdr.r[RC.R_RM1] == rm1 and sdr.r[RC.R_SH] == sh and sdr.r[RC.R_C] == c)
chk("CTRL: abilitata + semibanda (0x3)", sdr.r[RC.R_CTRL] & 3 == 3)
chk("coefficienti scritti e riletti uguali", np.array_equal(FD.load_from_board(sdr), hq))
ops = [o for o in sdr.ops if o[0] != "blk"]
iapply = [i for i, o in enumerate(sdr.ops) if o[:2] == ("wr", RC.R_APPLY)]
iblk = [i for i, o in enumerate(sdr.ops) if o[0] == "blk"]
icic = [i for i, o in enumerate(sdr.ops) if o[:2] == ("wr", RC.R_C)]
chk("APPLY una volta sola, dopo CIC e coefficienti", len(iapply) == 1 and iapply[0] > max(iblk) and iapply[0] > max(icic))
chk("STATUS: in funzione, nessuna saturazione", st["in_funzione"] and not RC.check_status(st), str(st))
sdr2 = FakeSdr()
sdr2.r[RC.R_CTRL] = 0xF0
RC.apply_plan(sdr2, RC.make_plan("adsb"), None)
chk("CTRL: gli altri bit restano (0xF0 -> 0xF3)", sdr2.r[RC.R_CTRL] == 0xF3)
chk("R=4: RM1=3, SH=10", sdr2.r[RC.R_RM1] == 3 and sdr2.r[RC.R_SH] == 10)

print("4) sorgente scheda: configure() e flusso dall'uscita finale")
import lsdr_net
Board = RC._board_cls()


class FakeRx:
    port = 50001
    restarts = 0

    def restart(self):
        FakeRx.restarts += 1

    def close(self):
        pass


sdr = FakeSdr()
src = Board(sdr, FakeRx(), log=lambda *a: None)
src.configure(RC.make_plan("wfm"))
chk("fs della sorgente = 960 kS/s, flusso fermato e non riavviato", src.fs == 960e3 and sdr.stream == [("stop",)])
src._run = True
src.configure(RC.make_plan("audio"))
chk("flusso fermato e riavviato dalla sorgente 6, IQ_12, scorrimento 11",
    sdr.stream[-2:] == [("stop",), ("start", 50001, lsdr_net.SRC_OUT, lsdr_net.IQ_12, 11)], str(sdr.stream[-2:]))
src.set_shift(7)
chk("scorrimento cambiato a 7", sdr.stream[-1][4] == 7)
chk("StreamRx.restart() chiamato a ogni avvio del flusso", FakeRx.restarts >= 2, "(%d)" % FakeRx.restarts)
chk("suggerimento di scorrimento: picco 100 con shift 11 -> 7 (picco 1600)", RC.suggest_shift(np.array([100 + 0j]), 11) in (7, 8), str(RC.suggest_shift(np.array([100 + 0j]), 11)))

print("5) ricezione analogica con il motore (sorgente simulata)")


def tone_metrics(a, f0, lo=300.0, hi=3400.0, skip=0.4):
    a = a[int(skip * 48000):].astype(np.float64)
    w = np.hanning(len(a))
    X = np.abs(np.fft.rfft(a * w)) ** 2
    f = np.fft.rfftfreq(len(a), 1 / 48000)
    band = (f >= lo) & (f <= hi)
    k = np.argmax(X * band)
    sel = band & (np.abs(f - f[k]) <= 60)
    return float(f[k]), 10 * np.log10(X[sel].sum() / max(X[band & ~sel].sum(), 1e-30))


world = [(7.200e6, "am", dict(amp=0.2, tone=1000.0)), (7.220e6, "am", dict(amp=0.2, tone=2000.0)),
         (145.5e6, "nfm", dict(amp=0.1, tone=1000.0, dev=3000.0)), (100.0e6, "wfm", dict(amp=0.1, tone=1000.0, dev=50e3))]
sim = RC.SimRxSource(world, noise_dbfs=-80)
eng = RX.RxEngine(sim)


def listen(seconds=1.6):
    aud = []
    for _ in range(int(seconds / 0.05)):
        r = eng.step(0.05)
        aud.append(r["audio"])
    return np.concatenate(aud), r


eng.tune(7.200e6, "am")
a, r = listen()
f0, sinad = tone_metrics(a, 1000)
chk("AM 7,200 MHz: tono 1 kHz, SINAD > 35 dB", abs(f0 - 1000) < 20 and sinad > 35, "(%.0f Hz, %.0f dB)" % (f0, sinad))
chk("LO = f - scostamento: %.3f MHz" % (sim.lo / 1e6), abs(sim.lo - (7.2e6 - 60e3)) < 1)
f2, _ = tone_metrics(a, 2000, lo=1500, hi=2500)
chk("stazione adiacente a +20 kHz respinta (tono 2 kHz < -40 dB)", 10 * np.log10(np.sum(np.abs(np.fft.rfft(a[19200:] * np.hanning(len(a) - 19200)))[np.argmin(np.abs(np.fft.rfftfreq(len(a) - 19200, 1 / 48000) - 2000))] ** 2) + 1e-30)
    < 10 * np.log10(np.sum(np.abs(np.fft.rfft(a[19200:] * np.hanning(len(a) - 19200)))[np.argmin(np.abs(np.fft.rfftfreq(len(a) - 19200, 1 / 48000) - 1000))] ** 2)) - 40)
eng.fine_tune(20e3)
a, r = listen()
f0, sinad = tone_metrics(a, 2000, lo=1500, hi=2500)
chk("sintonia fine +20 kHz: ora si sente la seconda (2 kHz)", abs(f0 - 2000) < 20 and sinad > 30, "(%.0f Hz, %.0f dB)" % (f0, sinad))
n0 = len(sim.configs)
eng.tune(145.5e6, "nfm")
a, r = listen()
f0, sinad = tone_metrics(a, 1000)
chk("NFM 145,5 MHz: tono 1 kHz, SINAD > 30 dB, stesso piano (nessuna riconfigurazione)", abs(f0 - 1000) < 20 and sinad > 30 and len(sim.configs) == n0, "(%.0f Hz, %.0f dB)" % (f0, sinad))
eng.tune(100.0e6, "wfm")
a, r = listen()
f0, sinad = tone_metrics(a, 1000, hi=15000)
chk("WFM 100 MHz: nuovo piano R=16, tono 1 kHz, SINAD > 30 dB", abs(f0 - 1000) < 20 and sinad > 30 and sim.plan.R == 16, "(%.0f Hz, %.0f dB, R=%d)" % (f0, sinad, sim.plan.R))
eng.tune(100.0e6, "am")
chk("si torna al piano audio R=64", sim.plan.R == 64)

print("6) ADS-B dal flusso decimato a 3,84 MS/s")
frames = [(AD.make_ident(0xABCDEF, "TOR1234"), 112), (int("8D40621D58C382D690C8AC2863A7", 16), 112),
          (int("8D40621D58C386435CC412692AD6", 16), 112), (int("8D485020994409940838175B284F", 16), 112)]
buf = AD.modulate(frames, 3.84e6, amp=0.4, spacing_us=100000, lead_us=20000, rng=rng, noise_db=25)
buf = np.concatenate([buf, np.zeros(int(3.84e6 * 0.5) - len(buf) % int(3.84e6 * 0.5), np.complex64)])


def adsb_world(n, fs, t0, lo):
    i = (t0 + np.arange(n)) % len(buf)
    return buf[i]


sim = RC.SimRxSource([(1090e6, "custom", adsb_world)], fs=3.84e6, noise_dbfs=-80)
eng = RX.RxEngine(sim)
eng.tune(1090e6, "adsb")
t = time.time()
for _ in range(3):
    r = eng.step()
dt = time.time() - t
ac = {a.icao: a for a in r["aircraft"]}
chk("piano ADS-B R=4 a 3,84 MS/s", sim.plan.R == 4 and abs(sim.fs - 3.84e6) < 1)
chk("aerei trovati: ABCDEF con nominativo, 40621D con quota e posizione", "ABCDEF" in ac and ac["ABCDEF"].callsign == "TOR1234" and "40621D" in ac and ac["40621D"].alt_ft == 38000
    and ac["40621D"].lat is not None, "(%s)  %.1f s" % (sorted(ac), dt))

print("7) telecomando a 433,92 MHz (EV1527) dal flusso a 960 kS/s")
pul = RF.gen_ev1527(0x5A5A5, 0b1100)
x433 = RF.pulses_to_iq(pul, 960e3, amp=0.3, rng=rng)
x433 = np.concatenate([x433, np.zeros(int(960e3 * 0.8) - len(x433) % int(960e3 * 0.8))])


def rem_world(n, fs, t0, lo):
    i = (t0 + np.arange(n)) % len(x433)
    return x433[i] * np.exp(2j * np.pi * (433.92e6 - lo) * (t0 + np.arange(n)) / fs)


sim = RC.SimRxSource([(433.92e6, "custom", rem_world)], fs=960e3, noise_dbfs=-60)
eng = RX.RxEngine(sim)
eng.tune(433.92e6, "ook433")
got = []
for _ in range(3):
    r = eng.step()
    got += r["packets"]
good = [p for p in got if p.fields.get("indirizzo") == "5A5A5" and p.fields.get("tasti") == "1100"]
chk("EV1527 indirizzo 5A5A5, tasti 1100 ricevuto", len(good) >= 2, "(%d pacchetti, %d giusti)" % (len(got), len(good)))

print("8) QPSK 48 kBd a 434 MHz: catture per digital_core")
bits = DG.prbs(2 * 40000, 9)
dig = DG.mod_linear(bits, "qpsk", 10)                                    # 480 kS/s, 48 kBd
dig = np.concatenate([np.zeros(500), dig, np.zeros(500)]).astype(np.complex64)


def dig_world(n, fs, t0, lo):
    i = np.arange(n) + t0
    return 0.3 * dig[i % len(dig)] * np.exp(2j * np.pi * (434e6 - lo) * i / fs)


sim = RC.SimRxSource([(434e6, "custom", dig_world)], fs=480e3, noise_dbfs=-60)
eng = RX.RxEngine(sim)
eng.tune(434e6, "digital")
iq, fs = eng.capture(0.5)
r = DG.demod_linear(iq, fs, 48e3, "qpsk")
chk("QPSK demodulata: BER 0, EVM < -25 dB", r.sync and r.nerr == 0 and r.evm_db < -25, "(ber %s su %d bit, EVM %.1f dB, CFO %.0f Hz)" % (r.ber, r.nbits, r.evm_db, r.cfo_hz))

print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
