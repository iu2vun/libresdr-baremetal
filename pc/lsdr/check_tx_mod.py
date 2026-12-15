"""Verifica dei generatori di modulazione di tx_mod.py con demodulazione indipendente (nessuna scheda)."""
import argparse
import numpy as np
import tx_mod as M

ok_all = True
def chk(n, ok, e=""):
    global ok_all; ok_all &= bool(ok); print("  [%s] %s %s" % ("OK " if ok else "KO ", n, e))

def A(**k):
    d = dict(tone=1000.0, depth=0.8, dev=3000.0, baud=2400.0, khz=100.0, text=None, wav=None, lsb=False, sec=1.0)
    d.update(k); return argparse.Namespace(**d)

fs = 960e3
def tone_hz(x, fs):
    n = len(x); f = np.fft.rfftfreq(n, 1 / fs); s = np.abs(np.fft.rfft(x * np.hanning(n))); return f[np.argmax(s[1:]) + 1]

z = M.make("am", fs, A()); chk("AM: lunghezza multipla di 32 e periodo intero", len(z) % 32 == 0)
chk("AM: tono demodulato 1 kHz", abs(tone_hz(np.abs(z) - np.mean(np.abs(z)), fs) - 1000) < 5)
z = M.make("nfm", fs, A()); d = np.angle(z[1:] * np.conj(z[:-1])) * fs / (2 * np.pi)
chk("NFM: tono 1 kHz e deviazione 3 kHz", abs(tone_hz(d, fs) - 1000) < 5 and abs(np.max(d) - 3000) < 60, "(%.0f Hz)" % np.max(d))
z = M.make("wfm", fs, A(dev=75e3)); d = np.angle(z[1:] * np.conj(z[:-1])) * fs / (2 * np.pi)
chk("WFM: deviazione 75 kHz", abs(np.max(d) - 75e3) < 1500, "(%.0f Hz)" % np.max(d))
z = M.make("ssb", fs, A()); f = np.fft.fftshift(np.fft.fftfreq(len(z), 1 / fs)); s = np.abs(np.fft.fftshift(np.fft.fft(z)))
chk("SSB USB: riga a +1 kHz, banda opposta soppressa", abs(f[np.argmax(s)] - 1000) < 5 and s[np.argmin(abs(f + 1000))] < 0.01 * s.max())
z = M.make("cw", fs, A()); chk("CW: riga a 100 kHz", abs(tone_hz(z.real, fs) - 100e3) < 200)
z = M.make("fsk", fs, A(dev=2400.0)); chk("FSK: multiplo di 32, ampiezza costante", len(z) % 32 == 0 and np.std(np.abs(z)) < 1e-6)
z = M.make("ook", fs, A(baud=1000.0, text="TORNADO")); e = np.abs(z)
chk("OOK: due livelli", e.max() > 0.9 and e.min() < 0.1 and len(z) % 32 == 0)
for m in ("bpsk", "qpsk"):
    z = M.make(m, fs, A(baud=10e3)); sps = int(round(fs / 10e3))
    y = np.convolve(np.concatenate([z[-8 * sps:], z, z[:8 * sps]]), M.rrc(0.35, sps), "same")[8 * sps:-8 * sps]   # filtro adattato
    sym = y[::sps]; sym = sym / np.mean(np.abs(sym))
    n = 2 if m == "bpsk" else 4
    ph = np.angle(sym ** n); err = np.std(np.angle(np.exp(1j * (ph - np.angle(np.mean(np.exp(1j * ph)))))))
    ref = np.abs(sym)
    chk(m.upper() + ": dopo il filtro adattato i simboli stanno sulla costellazione", err < 0.1 and np.std(ref) < 0.1, "(fase %.3f rad, modulo %.3f)" % (err, np.std(ref)))
print("ESITO: " + ("TUTTO OK" if ok_all else "CI SONO ERRORI"))
