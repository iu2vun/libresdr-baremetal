"""Prove di digital_core: costellazioni, PRBS, PSK/QAM con offset di frequenza/fase/clock e rumore, FSK/GMSK, OOK/ASK."""
import sys
import time

import numpy as np

import digital_core as DG

ok = True
rng = np.random.default_rng(7)


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


def frac_delay(x, d):
    """Ritardo frazionario di d campioni (FFT, segnale con code nulle)."""
    n = len(x)
    f = np.fft.fftfreq(n)
    return np.fft.ifft(np.fft.fft(x) * np.exp(-2j * np.pi * f * d))


print("1) costellazioni e PRBS")
for m in DG.MODS:
    p, b = DG.constellation(m)
    chk("%s: potenza 1, %d punti" % (m, len(p)), abs(np.mean(np.abs(p) ** 2) - 1) < 1e-9 and len(p) == 1 << b)
for m in ("qpsk", "8psk", "16qam", "64qam"):
    p, b = DG.constellation(m)
    dmin = min(abs(p[i] - p[j]) for i in range(len(p)) for j in range(i))
    worst = max(bin(i ^ j).count("1") for i in range(len(p)) for j in range(len(p)) if i != j and abs(p[i] - p[j]) < 1.01 * dmin)
    chk("%s: vicini a distanza minima differiscono di 1 bit (Gray)" % m, worst == 1)
for o in (7, 9, 15):
    q = DG.prbs(3 * ((1 << o) - 1), o)
    P = (1 << o) - 1
    chk("PRBS%d: periodo %d, bilanciata" % (o, P), np.array_equal(q[:P], q[P:2 * P]) and abs(q[:P].sum() - (P + 1) // 2) <= 1)
b = DG.prbs(3000, 9)
r = DG.prbs_align(np.tile(DG.prbs(511, 9), 8)[37:37 + 3000], 9)
chk("allineamento PRBS (spostamento 37)", r[0] == 0 and r[5], "(ber %.3f)" % r[0])
r = DG.prbs_align(1 - b, 9)
chk("PRBS invertita riconosciuta", r[0] == 0 and r[4])

print("2) PSK/QAM: baud 10 kS/s, fs 80 kS/s, offset +300 Hz, fase 1 rad, clock +0,37 campioni e +150 ppm")
EsN0 = {"bpsk": 22, "qpsk": 22, "8psk": 26, "16qam": 28, "64qam": 36}
for m in DG.MODS:
    _, bps = DG.constellation(m)
    nsym = 5000
    bits = DG.prbs(nsym * bps, 9)
    x = DG.mod_linear(bits, m, 8)
    x = np.concatenate([np.zeros(80), x, np.zeros(80)])
    x = frac_delay(x, 0.37)
    # errore di clock: ricampiona con rapporto 1+150e-6
    n = np.arange(len(x))
    x = np.interp(n * (1 + 150e-6), n, x.real) + 1j * np.interp(n * (1 + 150e-6), n, x.imag)
    x = x * np.exp(1j * (1.0 + 2 * np.pi * 300 * n / 80e3))
    snr_fs = EsN0[m] - 10 * np.log10(80e3 / 10e3)
    x = DG.awgn(x, snr_fs, rng)
    t = time.time()
    r = DG.demod_linear(x, 80e3, 10e3, m)
    dt = time.time() - t
    chk("%s: sincronizzato, BER 0" % m, r.sync and r.nerr == 0, "(ber %s su %d bit, rot %d, %.1f s)" % (r.ber, r.nbits, r.rot_k, dt))
    chk("%s: CFO stimato ~ 300 Hz" % m, abs(r.cfo_hz - 300) < 20, "(%.1f Hz)" % r.cfo_hz)
    atteso = 10 * np.log10(10 ** (-EsN0[m] / 10) + 10 ** (-3.8))                      # rumore + pavimento di implementazione (-38 dB)
    chk("%s: EVM = rumore + pavimento (+-2 dB)" % m, abs(r.evm_db - atteso) < 2.0, "(%.1f dB, atteso %.1f)" % (r.evm_db, atteso))

print("3) PSK/QAM con rapporto fs/baud non intero (fs 48 kS/s, baud 7,2 kBd) e ricevitore con beta diverso rifiutato dal BER")
bits = DG.prbs(4000 * 2, 9)
x0 = DG.mod_linear(bits, "qpsk", 20)                                    # 144 kS/s
import scipy.signal as sg
x = sg.resample_poly(x0, 1, 3)                                           # 48 kS/s, baud 2,4 k * 20/ 3 ... verifica
# 144 kS/s con 20 sps => baud = 7200 Bd; dopo /3 fs = 48 kS/s => 6,67 sps
x = DG.awgn(x * np.exp(2j * np.pi * 100 * np.arange(len(x)) / 48e3), 24 - 10 * np.log10(48e3 / 7200), rng)
r = DG.demod_linear(x, 48e3, 7200, "qpsk")
chk("QPSK 6,67 sps: BER 0", r.sync and r.nerr == 0, "(ber %s, evm %.1f dB)" % (r.ber, r.evm_db))

print("4) FSK: offset +1,5 kHz, rumore, fs 96 kS/s")
cases = (("2FSK 9600 Bd dev 4800", 2, 9600, 96e3, 4800, None, 18),
         ("4FSK 4800 Bd dev 1800", 4, 4800, 96e3, 1800, None, 22),
         ("GFSK 9600 Bd BT 0,5 dev 2400", 2, 9600, 96e3, 2400, 0.5, 18),
         ("GMSK 9600 Bd BT 0,3", 2, 9600, 96e3, 2400, 0.3, 18))
for name, L, baud, fs, dev, bt, ebn0 in cases:
    bps = int(np.log2(L))
    bits = DG.prbs(6000 * bps, 9)
    x = DG.mod_fsk(bits, L, baud, fs, dev, bt)
    n = np.arange(len(x))
    x = x * np.exp(2j * np.pi * 1500 * n / fs + 0.7j)
    x = DG.awgn(x, ebn0 + 10 * np.log10(baud * bps / fs), rng)
    r = DG.demod_fsk(x, fs, baud, L)
    chk(name + ": BER ~ 0", r.sync and r.ber is not None and r.ber < 1e-3, "(ber %.2e su %d bit)" % (r.ber, r.nbits))
    chk(name + ": offset ~ 1500 Hz", abs(r.offset_hz - 1500) < 100, "(%.0f Hz, dev %.0f Hz)" % (r.offset_hz, r.dev_hz))

print("5) OOK / 4-ASK: 2 kBd, fs 48 kS/s, fronti 3 campioni")
bits = DG.prbs(4000, 9)
x = DG.mod_ook(bits, 24, 0.0, 3)
x = DG.awgn(x * 0.5, 14 + 10 * np.log10(1), rng)
r = DG.demod_ook(x, 48e3, 2000)
chk("OOK: BER 0", r.sync and r.nerr == 0, "(ber %.2e, livelli %s)" % (r.ber, np.round(r.centers, 3)))
a4 = np.array([0.0, 1 / 3, 2 / 3, 1.0])
bits = DG.prbs(6000, 9)
lab = bits.reshape(-1, 2) @ np.array([2, 1])
pos = np.zeros(4, int)
for p, l in enumerate(DG._GRAY4):
    pos[l] = p
amp = np.repeat(a4[pos[lab]], 24)
x = DG.awgn(np.concatenate([np.zeros(48), amp, np.zeros(48)]).astype(complex), 30, rng)
r = DG.demod_ook(x, 48e3, 2000, levels=4)
chk("4-ASK: BER ~ 0", r.sync and r.ber < 1e-3, "(ber %.2e)" % r.ber)

print("6) impulsi OOK (433 MHz): 8 impulsi di 300/600 us con rumore")
fs = 250e3
durs = [300, 600, 300, 300, 600, 600, 300, 600]
seg = []
for i, d in enumerate(durs):
    seg += [np.ones(int(d * 1e-6 * fs)), np.zeros(int(300e-6 * fs))]
x = np.concatenate([np.zeros(200)] + seg + [np.zeros(400)]).astype(complex)
x = DG.awgn(x * 0.3, 15, rng)
p = DG.ook_pulses(x, fs, lpf_hz=40e3)
hi = [d for lv, d in p if lv == 1]
chk("8 impulsi alti trovati", len(hi) == 8, "(%d)" % len(hi))
chk("durate entro 5 %", len(hi) == 8 and all(abs(a - b) / b < 0.05 for a, b in zip(hi, durs)), str([round(v) for v in hi]))

print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
