"""Prove del motore numpy dsp_pc.py (toni e rumore sintetici, nessuna scheda):  py check_dsp_pc.py"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dsp_pc as D  # noqa: E402

FS = 30.72e6
fails = 0


def check(cond, msg):
    global fails
    print("  [%s] %s" % ("OK " if cond else "KO!", msg))
    if not cond:
        fails += 1


def tone(n, bin_pos, nfft, db, phase=0.3):
    a = D.FULL_SCALE * 10 ** (db / 20)
    k = np.arange(n)
    return (a * np.exp(1j * (2 * np.pi * bin_pos * k / nfft + phase))).astype(np.complex64)


rng = np.random.default_rng(1)

print("1. decodifica 12+12")
i = rng.integers(-2048, 2048, 100003)
q = rng.integers(-2048, 2048, 100003)
i[:4], q[:4] = (-2048, 2047, 0, -1), (2047, -2048, -1, 0)
raw = D.pack_iq12(i, q)
x = D.unpack_iq12(raw + b"\x55")                       # un byte in più va scartato
check(len(x) == len(i) and np.array_equal(x.real, i) and np.array_equal(x.imag, q), "pack/unpack senza errori, estremi compresi")
try:
    import lsdr_net
    ref = lsdr_net.unpack_iq12(raw)
    check(np.array_equal(ref, x), "identica a lsdr_net.unpack_iq12")
except Exception as e:                                    # noqa: BLE001
    print("  (confronto con lsdr_net saltato: %s)" % e)

print("2. banda equivalente delle finestre (ENBW)")
for name, c in D._WIN_COEF.items():
    th = (c[0] ** 2 + sum(a * a for a in c[1:]) / 2) / c[0] ** 2
    got = D.enbw_bins(name, 4096)
    check(abs(got - th) < 1e-6, "%-16s ENBW %.4f bin (teorica %.4f)" % (name, got, th))

print("3. livello di un tono (-20 dBFS), al centro del bin e a mezzo bin")
nfft = 1024
for name in D.WINDOWS:
    x = tone(8 * nfft, 100, nfft, -20)
    tr, nf = D.spectrum(x, nfft, name, detector="avg")
    pk = tr.max()
    check(abs(pk - (-20)) < 0.01, "%-16s bin centrato: %.3f dBFS, %d finestre" % (name, pk, nf))
loss = {}
for name in D.WINDOWS:
    x = tone(8 * nfft, 100.5, nfft, -20)
    loss[name] = -20 - D.spectrum(x, nfft, name, detector="avg")[0].max()
check(1.3 < loss["hann"] < 1.5, "scalloping Hann %.2f dB (atteso ~1,42)" % loss["hann"])
check(loss["flattop"] < 0.05, "scalloping flat-top %.3f dB (< 0,05)" % loss["flattop"])
check(loss["rect"] > 3.5, "scalloping rettangolare %.2f dB (atteso ~3,9)" % loss["rect"])

print("4. frequenza del picco e centro banda")
fc = 433.92e6
x = tone(16 * 4096, 4096 * 3.1e6 / FS, 4096, -30)
tr, _ = D.spectrum(x, 4096)
f = D.freq_axis(4096, FS, fc)
check(abs(f[np.argmax(tr)] - (fc + 3.1e6)) <= FS / 4096, "tono a +3,1 MHz: picco a %.4f MHz" % (f[np.argmax(tr)] / 1e6))
check(abs(f[2048] - fc) < 1e-6, "bin centrale = centro banda")

print("5. rumore bianco")
sig = 100.0
x = (sig * (rng.standard_normal(400 * 1024) + 1j * rng.standard_normal(400 * 1024))).astype(np.complex64)
for name in ("rect", "blackman-harris"):
    tr, nf = D.spectrum(x, 1024, name, overlap=0.0, detector="avg")
    meas = 10 * np.log10(np.mean(D.from_db(tr)))
    exp = 10 * np.log10(2 * sig ** 2 / D.FULL_SCALE ** 2 * D.enbw_bins(name, 1024) / 1024)
    check(abs(meas - exp) < 0.1, "%-16s livello medio %.2f dBFS/bin (atteso %.2f)" % (name, meas, exp))
check(abs(D.rbw_hz("rect", 1024, FS) - FS / 1024) < 1e-6, "RBW rettangolare = fs/N")
check(D.nfft_for_rbw(10e3, "blackman-harris", FS) == 8192, "nfft_for_rbw(10 kHz) = %d (atteso 8192)" % D.nfft_for_rbw(10e3, "blackman-harris", FS))

print("6. rivelatori (4 finestre con toni a -30, -20, -10, -25 dBFS)")
nfft = 256
x = np.concatenate([tone(nfft, 20, nfft, d) for d in (-30, -20, -10, -25)])
kk = nfft // 2 + 20
res = {d: D.spectrum(x, nfft, "rect", overlap=0.0, detector=d)[0][kk] for d in D.DETECTORS}
exp = {"peak": -10.0, "min": -30.0, "sample": -25.0,
       "avg": 10 * np.log10(np.mean([1e-3, 1e-2, 1e-1, 10 ** -2.5])), "logavg": (-30 - 20 - 10 - 25) / 4}
for d in D.DETECTORS:
    check(abs(res[d] - exp[d]) < 0.01, "%-7s %.3f dBFS (atteso %.3f)" % (d, res[d], exp[d]))
tr, nf = D.spectrum(x[:100], 256)
check(nf == 0 and np.all(tr <= D.FLOOR_DB), "campioni insufficienti: 0 finestre")

print("7. medie delle tracce")
t = lambda *v: np.array([10 * np.log10(a) for a in v])               # noqa: E731
a = D.TraceAverager("lin", 3)
outs = [a.update(t(p, 2 * p)) for p in (1.0, 2.0, 3.0, 4.0)]
check(abs(outs[3][0] - 10 * np.log10(3.0)) < 1e-9 and abs(outs[3][1] - 10 * np.log10(6.0)) < 1e-9, "lineare su 3: media delle ultime 3 in potenza")
a = D.TraceAverager("exp", 4)
a.update(t(1.0))
o = a.update(t(5.0))
check(abs(o[0] - 10 * np.log10(2.0)) < 1e-9, "esponenziale n=4: 1 -> 2 dopo un 5")
a = D.TraceAverager("maxhold")
a.update(t(2.0, 1.0))
o = a.update(t(1.0, 3.0))
check(abs(o[0] - 10 * np.log10(2.0)) < 1e-9 and abs(o[1] - 10 * np.log10(3.0)) < 1e-9, "max hold")
a = D.TraceAverager("minhold")
a.update(t(2.0, 1.0))
o = a.update(t(1.0, 3.0))
check(abs(o[0] - 0.0) < 1e-9 and abs(o[1] - 0.0) < 1e-9, "min hold")
a = D.TraceAverager("lin", 4)
a.update(t(1.0, 1.0))
o = a.update(t(1.0, 1.0, 1.0))
check(len(o) == 3, "cambio di lunghezza: si riparte")

print("8. spostamento in frequenza")
fsh = 1e6
n = 50000
x = tone(n, 4096 * fsh / FS, 4096, -10, phase=0.0)
sh = D.FreqShifter(FS, fsh)
y = np.concatenate([sh.process(x[s:e]) for s, e in zip((0, 7, 1000, 20001, 33333), (7, 1000, 20001, 33333, n))])
check(np.max(np.abs(y - np.mean(y))) < 1e-2 * D.FULL_SCALE * 10 ** (-10 / 20), "tono a 1 MHz portato a 0 Hz, fase continua tra i blocchi")
tr, _ = D.spectrum(y, 4096, "hann")
check(np.argmax(tr) == 2048, "picco nel bin centrale")
check(D.FreqShifter(FS, 0.0).process(x) is x, "spostamento nullo: nessuna copia")

print("9. velocita' (informativa)")
raw = D.pack_iq12(rng.integers(-2048, 2048, 4_000_000), rng.integers(-2048, 2048, 4_000_000))
t0 = time.perf_counter(); D.unpack_iq12(raw); dt = time.perf_counter() - t0
print("  decodifica 12+12: %.0f MS/s" % (4e6 / dt / 1e6))
xx = (rng.standard_normal(2_000_000) + 1j * rng.standard_normal(2_000_000)).astype(np.complex64)
t0 = time.perf_counter(); D.spectrum(xx, 4096, "blackman-harris", overlap=0.5); dt = time.perf_counter() - t0
print("  FFT 4096, Blackman-Harris, sovrapposizione 50%%: %.0f MS/s di ingresso" % (2e6 / dt / 1e6))

print("\nESITO:", "TUTTO OK" if fails == 0 else "%d PROVE FALLITE" % fails)
sys.exit(1 if fails else 0)
