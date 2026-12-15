"""Scansione del guadagno della catena con una riga CW stabile (spurio a ~100 MHz) portata a offset diversi.

  py diag_gain.py --freq 100e6 --plan wfm
  py diag_gain.py --freq 100e6 --plan audio

Per ogni offset d sposta il LO in modo che la riga cada a d Hz dal centro del flusso, misura la potenza della riga
nel flusso grezzo (sorgente 1) e in quello decimato (sorgente 6) e confronta con la risposta teorica di CIC + FIR +
semibanda. Stampa la tabella: dove 'extra' cresce c'e' il difetto."""
import argparse
import time

import numpy as np

import fir_design as FD
import lsdr_net
import rx_chain as RC
from check_rx_board import psd_db


def line_power(x, fs, fl, nfft, w=1e3, search=2e3):
    """Potenza integrata della riga attorno a fl, con il rumore tolto (media dei bin 3..10 kHz ai lati)."""
    f, p = psd_db(x, fs, nfft)
    m = (f >= fl - search) & (f <= fl + search)
    k = np.where(m)[0][np.argmax(p[m])]
    f0 = f[k]
    sel = (f >= f0 - w) & (f <= f0 + w)
    side = ((np.abs(f - f0) >= 3e3) & (np.abs(f - f0) <= 10e3))
    df = f[1] - f[0]
    lin = 10 ** (p / 10)
    base = np.median(lin[side]) if side.any() else 0.0
    pw = max(np.sum(lin[sel]) * df - base * sel.sum() * df, 1e-30)
    return f0, 10 * np.log10(pw), p[k] - 10 * np.log10(max(base, 1e-30))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--freq", type=float, default=100.0e6)
    ap.add_argument("--plan", default="wfm")
    ap.add_argument("--gain", type=int, default=40)
    ap.add_argument("--tap", type=int, default=6, help="uscita del PL da misurare: 4 CIC, 5 FIR, 6 finale (con semibanda)")
    ap.add_argument("--spur", type=float, default=0.0, help="frequenza RF della riga (Hz); 0 = cercarla vicino all'offset")
    ap.add_argument("--offsets", default="2e3,10e3,25e3,50e3,80e3,120e3,160e3,200e3,250e3,300e3")
    a = ap.parse_args()

    src = RC.connect_board(a.ip, log=lambda *x: print("   ", *x))
    src.set_gain(False, a.gain)
    plan = RC.make_plan(a.plan)
    print(plan.describe())
    hu = RC.design_fir(plan)
    fs_tap = plan.fs_out if a.tap == 6 else plan.fs_fir
    print("uscita %d: fs = %.0f S/s" % (a.tap, fs_tap))
    src.configure(plan)
    if not src._run:
        src.start()

    rate = {"v": 0.0}

    def grab(src_id, lo, n, fs):
        src.src_id = src_id
        src.set_center(lo)
        src._stream(False)
        src._stream(True)
        src.fs = fs
        t0, b0 = time.time(), src.bytes
        time.sleep(0.4)
        x = src.get_samples(n, timeout=4.0, fresh=True)
        rate["v"] = (src.bytes - b0) / 3.0 / max(time.time() - t0, 1e-3)
        return x

    lo0 = a.freq - plan.offset_hz
    x = grab(lsdr_net.SRC_RX1, lo0, 1 << 20, RC.FS_ADC)
    if x is None:
        raise SystemExit("nessun campione dal flusso grezzo (sorgente 1): controllare la scheda")
    if a.spur:
        f_spur, snr = a.spur, float("nan")
    else:
        f0, _, snr = line_power(x, RC.FS_ADC, plan.offset_hz, 1 << 18, search=15e3)
        f_spur = lo0 + f0
    print("spurio trovato a %.1f Hz (%.0f dB sopra il fondo)" % (f_spur, snr))

    print("%10s %10s %10s %9s %9s %9s" % ("offset Hz", "grezzo dB", "decim. dB", "misurato", "teorico", "extra"))
    offs = [float(v) for v in a.offsets.split(",")]
    offs = [d for d in offs if d < 0.95 * plan.usable_hz + plan.offset_hz]
    for d in offs + [-d for d in offs[:4]]:
        lo = f_spur - d
        xr = grab(lsdr_net.SRC_RX1, lo, 1 << 20, RC.FS_ADC)
        xd = grab(a.tap, lo, 1 << 19, fs_tap)
        if xr is None or xd is None:
            print("%10.0f  nessun campione" % d)
            continue
        fr, pr, sr = line_power(xr, RC.FS_ADC, d, 1 << 18)
        cand = [plan.fs_out, plan.fs_fir, plan.fs_adc / plan.R]
        fs_tap = min(cand, key=lambda c: abs(np.log(c / max(rate["v"], 1.0))))
        if d == offs[0]:
            print("    (velocita' misurata uscita %d: %.0f S/s -> uso fs = %.0f)" % (a.tap, rate["v"], fs_tap))
        nf = 1 << max(11, min(18, int(np.log2(len(xd) // 4))))
        fd, pd, sd = line_power(xd, fs_tap, d, nf)
        fth = np.array([fd])
        amp = FD.cic_mag(fth, plan.fs_adc, plan.R)
        if a.tap >= 5:
            amp = amp * FD.fir_amp(hu, fth, plan.fs_fir)
        if a.tap == 6 and plan.hb:
            amp = amp * FD.hb_amp(fth, plan.fs_fir)
        gth = 20 * np.log10(abs(float(amp[0])))
        gme = pd - pr
        print("%10.0f %10.1f %10.1f %+9.1f %+9.1f %+9.1f   (SNR %.0f/%.0f dB)" % (fd, pr, pd, gme, gth, gme - gth, sr, sd))
    src.src_id = lsdr_net.SRC_OUT


if __name__ == "__main__":
    main()
