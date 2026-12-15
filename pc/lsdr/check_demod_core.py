"""Prove del nucleo di demodulazione con segnali sintetici: frequenza e purezza dell'audio, reiezione della banda
laterale opposta, continuita' tra blocchi, squelch, offset del canale, rapporto di campionamento non intero."""
import sys

import numpy as np

import demod_core as DC

ok = True
rng = np.random.default_rng(3)


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


def run(fs, cfg, iq, blocks=None):
    d = DC.Demodulator(fs, cfg)
    if blocks is None:
        return d.process(iq)
    out, info, i = [], None, 0
    while i < len(iq):
        n = int(rng.integers(*blocks))
        a, info = d.process(iq[i:i + n])
        out.append(a)
        i += n
    return np.concatenate(out), info


def tone_metrics(a, f0, lo=300.0, hi=3400.0, skip=0.3):
    a = a[int(skip * 48000):].astype(np.float64)
    n = len(a)
    w = np.hanning(n)
    X = np.abs(np.fft.rfft(a * w)) ** 2
    f = np.fft.rfftfreq(n, 1 / 48000)
    band = (f >= lo) & (f <= hi)
    k = np.argmax(X * band)
    sel = band & (np.abs(f - f[k]) <= 60)
    return float(f[k]), 10 * np.log10(X[sel].sum() / max(X[band & ~sel].sum(), 1e-30)), float(np.sqrt(np.mean(a ** 2)))


def noise(n, p):
    return np.sqrt(p / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))


T = 1.5
print("1) decimatore con stato: a blocchi = tutto insieme")
x = noise(100000, 1.0)
h = DC.lowpass(20e3, 10e3, 240e3)
a = DC.Decimator(h, 5).process(x)
d = DC.Decimator(h, 5)
b = np.concatenate([d.process(x[i:i + n]) for i, n in zip(np.cumsum([0, 7, 1000, 3, 12345, 1]), [7, 1000, 3, 12345, 1])] +
                   [d.process(x[13356:])])
chk("uscita identica", np.allclose(a, b, atol=1e-10), "(len %d / %d)" % (len(a), len(b)))

print("2) AM a 240 kS/s, canale a +10 kHz, tono 1 kHz, modulazione 50%")
fs = 240e3
n = int(fs * T)
t = np.arange(n) / fs
sig = 0.2 * (1 + 0.5 * np.sin(2 * np.pi * 1000 * t)) * np.exp(2j * np.pi * 10e3 * t) + noise(n, 1e-8)
cfg = DC.DemodConfig("am", offset_hz=10e3, agc=False)
a, info = run(fs, cfg, sig)
f0, sinad, rms = tone_metrics(a, 1000)
chk("tono a 1 kHz", abs(f0 - 1000) < 20, "(%.1f Hz)" % f0)
chk("SINAD > 40 dB", sinad > 40, "(%.1f dB)" % sinad)
chk("ampiezza audio ~ 0,35*0,7/sqrt2", abs(rms - 0.5 * 0.7 / np.sqrt(2)) < 0.03, "(rms %.3f)" % rms)
chk("S-meter ~ -14 dBFS (portante 0,2 + bande)", abs(info["s_dbfs"] - 10 * np.log10(0.04 * 1.125)) < 1.0, "(%.1f)" % info["s_dbfs"])
a2, _ = run(fs, cfg, sig, blocks=(500, 9000))
m = min(len(a), len(a2))
e = np.max(np.abs(a[30000:m] - a2[30000:m]))
chk("continuita' a blocchi casuali (dopo il transitorio della portante)", e < 2e-3, "(%.1e)" % e)

print("3) NFM, deviazione 3 kHz, tono 1 kHz")
ph = 2 * np.pi * np.cumsum(3000 * np.sin(2 * np.pi * 1000 * t)) / fs
sig = 0.1 * np.exp(1j * ph) * np.exp(2j * np.pi * (-20e3) * t) + noise(n, 1e-8)
a, info = run(fs, DC.DemodConfig("nfm", offset_hz=-20e3), sig)
f0, sinad, rms = tone_metrics(a, 1000)
chk("tono a 1 kHz", abs(f0 - 1000) < 20, "(%.1f Hz)" % f0)
chk("SINAD > 30 dB", sinad > 30, "(%.1f dB)" % sinad)
chk("ampiezza ~ 3/5*0,8", abs(rms * np.sqrt(2) - 0.6 * 0.8) < 0.08, "(picco %.3f)" % (rms * np.sqrt(2)))

print("4) WFM, deviazione 50 kHz, tono 1 kHz")
ph = 2 * np.pi * np.cumsum(50e3 * np.sin(2 * np.pi * 1000 * t)) / fs
sig = 0.1 * np.exp(1j * ph) + noise(n, 1e-8)
a, info = run(fs, DC.DemodConfig("wfm"), sig)
f0, sinad, rms = tone_metrics(a, 1000, hi=15000)
chk("tono a 1 kHz", abs(f0 - 1000) < 20, "(%.1f Hz)" % f0)
chk("SINAD > 35 dB", sinad > 35, "(%.1f dB)" % sinad)

print("5) USB/LSB: tono a +-1500 Hz dalla portante soppressa")
for mode, sgn, opp in (("usb", +1, "lsb"), ("lsb", -1, "usb")):
    sig = 0.05 * np.exp(2j * np.pi * (sgn * 1500 + 5e3) * t) + noise(n, 1e-9)
    a, _ = run(fs, DC.DemodConfig(mode, offset_hz=5e3, agc=False), sig)
    f0, sinad, rms = tone_metrics(a, 1500)
    chk("%s: tono a 1500 Hz" % mode, abs(f0 - 1500) < 15, "(%.1f Hz, SINAD %.0f dB)" % (f0, sinad))
    a_o, _ = run(fs, DC.DemodConfig(opp, offset_hz=5e3, agc=False), sig)
    chk("%s: banda opposta respinta > 50 dB" % opp, 20 * np.log10(np.sqrt(np.mean(a[20000:] ** 2)) / max(np.sqrt(np.mean(a_o[20000:] ** 2)), 1e-12)) > 50)

print("6) CW: portante a +3 kHz, battimento a 700 Hz")
sig = 0.02 * np.exp(2j * np.pi * 3e3 * t) + noise(n, 1e-9)
a, _ = run(fs, DC.DemodConfig("cw", offset_hz=3e3), sig)
f0, sinad, rms = tone_metrics(a, 700, lo=200, hi=1500)
chk("tono a 700 Hz", abs(f0 - 700) < 10, "(%.1f Hz)" % f0)

print("7) squelch")
sq = DC.DemodConfig("nfm", squelch_db=-40.0)
a, info = run(fs, sq, noise(n, 1e-6))
chk("rumore: chiuso e muto", (not info["squelch_open"]) and np.max(np.abs(a[2000:])) == 0.0, "(S %.1f dBFS)" % info["s_dbfs"])
a, info = run(fs, sq, 0.1 * np.exp(1j * ph) + noise(n, 1e-8))
chk("segnale: aperto", info["squelch_open"] and np.max(np.abs(a)) > 0.05)

print("8) rapporto di campionamento non intero (250 kS/s) e lunghezza uscita")
fs2 = 250e3
n2 = int(fs2 * T)
t2 = np.arange(n2) / fs2
sig = 0.2 * (1 + 0.5 * np.sin(2 * np.pi * 1000 * t2)) + noise(n2, 1e-8)
a, info = run(fs2, DC.DemodConfig("am"), sig)
f0, sinad, _ = tone_metrics(a, 1000)
chk("tono a 1 kHz", abs(f0 - 1000) < 20 and sinad > 30, "(%.1f Hz, SINAD %.0f dB)" % (f0, sinad))
chk("durata uscita = %.2f s" % T, abs(len(a) / 48000 - T) < 0.02, "(%.3f s)" % (len(a) / 48000))

print("9) ingresso troppo lento")
try:
    DC.Demodulator(100e3, DC.DemodConfig("wfm"))
    chk("WFM a 100 kS/s rifiutato", False)
except ValueError:
    chk("WFM a 100 kS/s rifiutato", True)

print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
