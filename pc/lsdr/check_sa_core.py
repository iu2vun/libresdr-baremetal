"""Prove di sa_core.py (motore dell'analizzatore) con sorgente simulata e scheda finta:  py check_sa_core.py"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dsp_pc as D  # noqa: E402
import sa_core as S  # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print("  [%s] %s" % ("OK " if cond else "KO!", msg))
    if not cond:
        fails += 1


print("1. formati")
check(S.parse_freq("433.92") == 433.92e6, "433.92 -> MHz per default")
check(S.parse_freq("433,92 MHz") == 433.92e6 and S.parse_freq("2.4g") == 2.4e9 and S.parse_freq("100k") == 100e3, "virgola, unita' g/k")
check(S.parse_freq("1e6 hz") == 1e6 and S.parse_freq("500", 1e3) == 500e3, "notazione scientifica, unita' di default")
for bad in ("", "abc", "12 parsec"):
    try:
        S.parse_freq(bad)
        check(False, "%r deve essere rifiutato" % bad)
    except ValueError:
        check(True, "%r rifiutato" % bad)
check(S.fmt_hz(433.92e6) == "433.920000 MHz" and S.fmt_hz(2.4e9, 3) == "2.400 GHz", "fmt_hz")
check(S.parse_db("-20 dB") == -20 and S.parse_db("5,5") == 5.5, "parse_db")

print("2. parametri e piano")
p = S.Params(center=1e12, span=1e9, window="boh", avg_n=0, gain_db=200).clamped(30.72e6)
check(p.center == S.LO_MAX and p.span == 30.72e6 and p.window == "blackman-harris" and p.avg_n == 1 and p.gain_db == 73, "valori limitati")
check(S.Params.from_dict(p.to_dict()).to_dict() == p.to_dict() and S.Params.from_dict({"zzz": 1}).center == 433.92e6, "dizionario <-> parametri")
fs = 30.72e6
pl = S.make_plan(S.Params(span=24.576e6), fs)
check(pl.nfft == 1024 and pl.rbw_auto and 800 <= pl.k1 - pl.k0 <= 825, "span 24,6 MHz: nfft %d, RBW %.1f kHz, %d bin" % (pl.nfft, pl.rbw / 1e3, pl.k1 - pl.k0))
pl = S.make_plan(S.Params(span=100e3), fs)
check(pl.nfft == 65536 and pl.need <= S.MAX_NEED, "span 100 kHz: nfft %d (massimo), RBW %.0f Hz, %d campioni" % (pl.nfft, pl.rbw, pl.need))
pl = S.make_plan(S.Params(span=10e6, rbw=10e3), fs)
check(not pl.rbw_auto and pl.rbw <= 10e3 and pl.nfft == 8192, "RBW 10 kHz richiesta: nfft %d, RBW %.0f Hz" % (pl.nfft, pl.rbw))

print("3. spazzolata su sorgente simulata")
src = S.SimSource(fs, realtime=False)
an = S.Analyzer(src)
P0 = S.Params(center=433.92e6, span=24.576e6, window="flattop", rbw=60e3)
src.set_center(P0.center)
sw = an.sweep(P0)
i = S.peak_index(sw.y)
check(abs(sw.f[i] - 433.92e6) <= sw.plan.df, "picco a %.4f MHz (atteso 433,92)" % (sw.f[i] / 1e6))
check(abs(sw.y[i] + 30) < 0.3, "livello del tono: %.2f dBFS (atteso -30)" % sw.y[i])
check(sw.f[0] >= 433.92e6 - 12.3e6 and sw.f[-1] <= 433.92e6 + 12.4e6 and sw.n_frames >= 6, "ritaglio entro lo span, %d finestre" % sw.n_frames)
floor = np.median(sw.y)
check(-120 < floor < -85, "pavimento di rumore %.1f dBFS" % floor)
found = [S.peak_index(sw.y)]
for _ in range(3):
    nx = S.next_peak(sw.y, found[-1], +1)
    if nx is None:
        break
    found.append(nx)
check(len(found) >= 2, "marcatore: %d picchi trovati (%s)" % (len(found), ", ".join("%.2f" % (sw.f[k] / 1e6) for k in found)))
src.set_center(436e6)
sw = an.sweep(S.Params(center=436e6, span=1e6, window="flattop", rbw=10e3))
i = S.peak_index(sw.y)
check(abs(sw.f[i] - 436e6) <= sw.plan.df and abs(sw.y[i] + 45) < 0.3, "centro 436 MHz: picco %.3f MHz a %.2f dBFS" % (sw.f[i] / 1e6, sw.y[i]))
sw = an.sweep(S.Params(center=436e6, span=1e6, window="flattop", rbw=10e3, detector="peak"))
check(sw.y.max() >= -45.5, "rivelatore di picco")

print("4. medie tra spazzolate")
src.set_center(433.92e6)
pa = S.Params(center=433.92e6, span=10e6, avg_mode="exp", avg_n=8, window="hann")
s1 = an.sweep(pa)
for _ in range(10):
    s2 = an.sweep(pa)
check(s2.count == 11, "contatore delle tracce combinate: %d" % s2.count)
pm = S.Params(center=433.92e6, span=10e6, avg_mode="off", window="hann")
v_off = np.std(np.diff(an.sweep(pm).y[150:290]))
v_exp = np.std(np.diff(s2.y[150:290]))
check(v_exp < v_off * 0.7, "la media esponenziale liscia il rumore (%.2f -> %.2f dB)" % (v_off, v_exp))
pb = S.Params(center=433.92e6, span=10e6, avg_mode="exp", avg_n=8, window="hann", rbw=20e3)
check(an.sweep(pb).count == 1, "cambio di RBW: la media riparte")

print("5. riduzione per la visualizzazione")
f = np.arange(10000, dtype=float)
y = np.zeros(10000)
y[4321] = 5.0
fr, yr = S.reduce_for_display(f, y, 1000)
check(len(yr) <= 1100 and yr.max() == 5.0, "%d punti, il picco resta" % len(yr))
fr, yr = S.reduce_for_display(f[:500], y[:500], 1000)
check(len(yr) == 500, "pochi punti: nessuna riduzione")

print("6. salvataggio CSV")
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "t.csv")
    S.save_csv(path, sw, pm)
    rows = [r for r in open(path, encoding="utf-8").read().splitlines() if not r.startswith("#")]
    check(rows[0] == "frequenza_Hz,livello_dBFS" and len(rows) == len(sw.f) + 1, "%d righe" % (len(rows) - 1))


class FakeParser:
    seq_err = gap_err = 0

    def reset(self): pass


class FakeRx:
    port = 50123
    lost_dgrams = 0

    def restart(self):
        pass

    def __init__(self):
        self.parser = FakeParser()
        self.pending = []

    def poll(self, t=0.02):
        out, self.pending = self.pending, []
        if not out:
            import time
            time.sleep(min(t, 0.005))
        return out

    def close(self): pass


class FakeSdr:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def f(*a, **k):
            self.calls.append((name, a))
            return {"rx_fs_hz": 30720000, "ready": 1} if name == "ad_status" else None
        return f


print("7. sorgente della scheda (pacchetti finti)")
import time  # noqa: E402
sdr, rx = FakeSdr(), FakeRx()
bs = S.BoardSource(sdr, rx)
bs.start()
check(sdr.calls and sdr.calls[0][0] == "stream_start", "avvio dello streaming")
n_pkt = 2730
k = np.arange(200 * n_pkt)
sig = (800 * np.exp(2j * np.pi * 0.05 * k)).astype(np.complex64)


def packet(idx, ts_shift=0):
    seg = sig[idx * n_pkt:(idx + 1) * n_pkt]
    return {"type": 1, "ts": idx * n_pkt + ts_shift, "nsmp": n_pkt,
            "raw": D.pack_iq12(np.rint(seg.real).astype(int), np.rint(seg.imag).astype(int)) + b"\0" * 2}


rx.pending = [packet(i) for i in range(0, 10)]
time.sleep(0.1)
x = bs.get_samples(5 * n_pkt, timeout=1.0)
check(x is not None and len(x) == 5 * n_pkt and np.max(np.abs(x - sig[5 * n_pkt:10 * n_pkt])) <= 1.0, "ultimi 5 pacchetti decodificati correttamente")
check(bs.get_samples(20 * n_pkt, timeout=0.15) is None, "campioni insufficienti: None dopo il timeout")
rx.pending = [packet(i) for i in range(10, 13)] + [packet(i, ts_shift=77) for i in range(15, 22)]    # buco dopo il pacchetto 12
time.sleep(0.1)
x = bs.get_samples(6 * n_pkt, timeout=1.0)
check(x is not None and np.max(np.abs(x - sig[16 * n_pkt:22 * n_pkt])) <= 1.0, "dopo un buco si usano solo campioni contigui")
check(bs.get_samples(8 * n_pkt, timeout=0.15) is None, "il buco non viene attraversato")
bs.flush(0.0)
rx.pending = [packet(i) for i in range(30, 36)]
time.sleep(0.1)
a = bs.get_samples(3 * n_pkt, timeout=1.0, fresh=True)
rx.pending = [packet(i) for i in range(36, 39)]
time.sleep(0.1)
b = bs.get_samples(3 * n_pkt, timeout=1.0, fresh=True)
check(a is not None and b is not None and np.max(np.abs(b - sig[36 * n_pkt:39 * n_pkt])) <= 1.0, "modo fresh: solo campioni nuovi, mai gia' usati")
bs.set_center(900e6)
bs.set_gain(True, 30)
bs.set_gain(False, 40)
names = [c[0] for c in sdr.calls]
check("set_rx_lo" in names and names.count("set_gc_mode") == 2 and "set_rx_gain" in names, "comandi LO e guadagno inoltrati")
bs.rx.pending = [packet(40)]
bs.flush(0.3)
rx.pending = [packet(41)]
time.sleep(0.1)
check(bs.get_samples(n_pkt, timeout=0.1) is None, "dopo il cambio di centro si scartano i campioni di assestamento")
bs.close()
check(sdr.calls[-1][0] == "close" and any(c[0] == "stream_stop" for c in sdr.calls), "chiusura: stream_stop e close")

print("\nESITO:", "TUTTO OK" if fails == 0 else "%d PROVE FALLITE" % fails)
sys.exit(1 if fails else 0)
