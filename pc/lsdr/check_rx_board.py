"""Verifica sulla scheda della catena decimata (R > 1, semibanda, FIR, tap 6) con un segnale reale qualsiasi
(una stazione FM, il rumore del Wi-Fi a 2,4 GHz...). Per ogni piano: velocita' reale del flusso, saturazioni, picchi dello
spettro, livello della banda rispetto al flusso grezzo (guadagno di catena) e, a richiesta, un WAV demodulato.

  py check_rx_board.py --freq 100.0e6                         (FM broadcast: prova WFM, audio e ook433)
  py check_rx_board.py --freq 100.0e6 --mode wfm --wav fm.wav --seconds 8
  py check_rx_board.py --freq 1090e6 --mode adsb --seconds 30  (elenco aerei)
  py check_rx_board.py --sim                                  (senza scheda: solo per vedere che gira)"""
import argparse
import sys
import time
import wave

import numpy as np
import scipy.signal as sg

import adsb_core as AD
import rx_chain as RC
import fir_design as FD
import rx_core as RX


def psd_db(x, fs, nfft=4096):
    f, p = sg.welch(x, fs, nperseg=nfft, return_onesided=False, window="hann", noverlap=nfft // 2)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    return f, 10 * np.log10(p / (2048.0 ** 2 * 2) + 1e-30)          # dBFS/Hz (tono a 2048 = 0 dBFS)


def band_mean_db(f, p, a, b):
    m = (f >= a) & (f <= b)
    return 10 * np.log10(np.mean(10 ** (p[m] / 10)))


def peaks(f, p, n=3, guard=2e3):
    out, pp = [], p.copy()
    for _ in range(n):
        k = int(np.argmax(pp))
        out.append((f[k], pp[k]))
        pp[np.abs(f - f[k]) < guard] = -300
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--freq", type=float, default=100.0e6)
    ap.add_argument("--mode", default=None, help="modo da provare con audio/pacchetti: am nfm wfm usb lsb cw adsb ook433")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--wav", default=None)
    ap.add_argument("--gain", type=int, default=40, help="guadagno RX manuale in dB (0 = AGC)")
    ap.add_argument("--sim", action="store_true")
    a = ap.parse_args(argv)

    log = lambda *x: print("   ", *x)                                  # noqa: E731
    if a.sim:
        src = RC.SimRxSource([(a.freq, "wfm", dict(amp=0.1, tone=1000.0, dev=50e3))], noise_dbfs=-70)
        raw = lambda n: src.get_samples(n)                             # noqa: E731
    else:
        import lsdr_net
        src = RC.connect_board(a.ip, log=log)
        src.set_gain(a.gain == 0, a.gain or 40)
        raw = None
    eng = RX.RxEngine(src, log)
    res = []

    def row(name, ok, extra=""):
        res.append(bool(ok))
        print("  [%s] %s %s" % ("OK " if ok else "KO ", name, extra))

    print("1) piani della catena a f = %.3f MHz" % (a.freq / 1e6))
    for kind in ("audio", "wfm", "ook433", "adsb"):
        plan = RC.make_plan(kind)
        print("-", plan.describe())
        # riferimento grezzo (sorgente 1) con lo stesso LO
        lo = a.freq - plan.offset_hz
        ref_db = None
        raw_f = raw_p = None
        if not a.sim:
            src.src_id = lsdr_net.SRC_RX1
            src.set_center(lo)
            src.start() if not src._run else None
            src._stream(False)
            src._stream(True)
            src.fs = RC.FS_ADC
            time.sleep(0.3)
            x = src.get_samples(1 << 20, timeout=3.0, fresh=True)
            if x is not None:
                f, p = psd_db(x, RC.FS_ADC, 1 << 14)
                raw_f, raw_p = psd_db(x, RC.FS_ADC, 1 << 18)   # circa 117 Hz per bin: la riga CW deve emergere
                lo_b, hi_b = plan.offset_hz - 0.3 * plan.usable_hz, plan.offset_hz + 0.3 * plan.usable_hz
                ref_db = band_mean_db(f, p, min(lo_b, hi_b), max(lo_b, hi_b))
            src.src_id = lsdr_net.SRC_OUT
        st = src.configure(plan)
        eng.plan = plan
        src.set_center(lo)
        if not a.sim:
            src._stream(False)
            src._stream(True)
        time.sleep(0.4)
        t0, b0 = time.time(), getattr(src, "bytes", 0)
        n = int(plan.fs_out * 0.5)
        x = src.get_samples(n, timeout=4.0, fresh=True)
        t1 = time.time()
        if x is None:
            row("flusso presente", False, "(nessun campione ricevuto)")
            continue
        time.sleep(1.0)
        s = src.status()
        fs_meas = (getattr(src, "bytes", 0) - b0) / 3.0 / (time.time() - t0) if not a.sim else plan.fs_out
        row("velocita' del flusso = %.0f S/s (+-3 %%)" % plan.fs_out, abs(fs_meas / plan.fs_out - 1) < 0.03, "(misurata %.0f S/s)" % fs_meas)
        sat = RC.check_status(st)
        row("catena in funzione, nessuna saturazione", not sat, "(%s, STATUS 0x%X)" % (", ".join(sat) or "ok", st.get("status", 0)))
        row("nessuna perdita di datagrammi", s.get("lost_dgrams", 0) == 0, "(%s)" % s.get("lost_dgrams", 0))
        f, p = psd_db(x, plan.fs_out, 2048)
        print("    picchi (Hz dal centro del flusso, dBFS/Hz):", ", ".join("%+.0f %.1f" % q for q in peaks(f, p)))
        print("    continua del convertitore: %.1f dBFS/Hz a 0 Hz, fondo %.1f dBFS/Hz" % (p[np.argmin(np.abs(f))], np.median(p)))
        print("    scorrimento suggerito per riempire la scala: %d (adesso %d)" % (RC.suggest_shift(x, src.shift), src.shift))
        if ref_db is not None:
            lo_b, hi_b = plan.offset_hz - 0.3 * plan.usable_hz, plan.offset_hz + 0.3 * plan.usable_hz
            dec_db = band_mean_db(f, p, min(lo_b, hi_b), max(lo_b, hi_b))
            row("guadagno catena vicino a quello del flusso grezzo (+-4 dB)", abs(dec_db - ref_db) < 4.0, "(grezzo %.1f, decimato %.1f dBFS/Hz, differenza %+.1f dB)" % (ref_db, dec_db, dec_db - ref_db))
            # riga CW stabile (spurio/portante) vicino all'offset: confronto di potenza integrata, grezzo contro decimato,
            # con la risposta teorica di CIC + FIR + semibanda a quella frequenza
            if raw_f is not None:
                def _line(ff, pp, w):
                    m = (ff >= plan.offset_hz - 5e3) & (ff <= plan.offset_hz + 5e3)
                    if not m.any():
                        return None
                    k = np.where(m)[0][np.argmax(pp[m])]
                    fl = ff[k]
                    sel = (ff >= fl - 1e3) & (ff <= fl + 1e3)
                    side = (np.abs(ff - fl) >= 3e3) & (np.abs(ff - fl) <= 10e3)
                    df = ff[1] - ff[0]
                    lin = 10 ** (pp / 10)
                    base = np.median(lin[side]) if side.any() else 0.0
                    pw = max(np.sum(lin[sel]) * df - base * sel.sum() * df, 1e-30)
                    return fl, 10 * np.log10(pw), pp[k] - 10 * np.log10(max(base, 1e-30))
                nf_d = 1 << max(11, min(18, int(np.log2(len(x) // 4))))
                fd_, pd_ = psd_db(x, plan.fs_out, nf_d)
                lr, ld = _line(raw_f, raw_p, 3e3), _line(fd_, pd_, 3e3)
                if lr and ld and lr[2] > 10 and ld[2] > 10 and abs(lr[0] - ld[0]) < 3e3:
                    hu = RC.design_fir(plan)
                    fth = np.array([ld[0]])
                    amp = FD.cic_mag(fth, plan.fs_adc, plan.R) * FD.fir_amp(hu, fth, plan.fs_fir)
                    if plan.hb:
                        amp = amp * FD.hb_amp(fth, plan.fs_fir)
                    g_th = 20 * np.log10(abs(float(amp[0])))
                    g_me = ld[1] - lr[1]
                    row("riga a %+.0f Hz: guadagno teorico %+.1f dB (tolleranza -3,5/+1 dB; perdita costante nota ~1,8 dB)" % (ld[0], g_th), -3.5 < g_me - g_th < 1.0, "(misurato %+.1f dB, riga %.0f dB sopra il fondo)" % (g_me, ld[2]))
                else:
                    print("    (nessuna riga CW abbastanza forte vicino all'offset: confronto di riga saltato)")

    if a.mode:
        print("2) modo %s per %.0f s" % (a.mode, a.seconds))
        eng.tune(a.freq, a.mode)
        if a.mode in RX.ANALOG:
            aud, t0 = [], time.time()
            while time.time() - t0 < a.seconds:
                r = eng.step(0.1)
                if r:
                    aud.append(r["audio"])
            if aud:
                au = np.concatenate(aud)
                print("    S-meter %.1f dBFS, squelch %s, audio %.1f s, picco %.2f" % (r["s_dbfs"], "aperto" if r["squelch_open"] else "chiuso", len(au) / 48000, np.max(np.abs(au))))
                if a.wav:
                    with wave.open(a.wav, "wb") as w:
                        w.setnchannels(1)
                        w.setsampwidth(2)
                        w.setframerate(48000)
                        w.writeframes((np.clip(au, -1, 1) * 32000).astype("<i2").tobytes())
                    print("    scritto", a.wav)
        elif a.mode == "adsb":
            t0 = time.time()
            nfr = 0
            while time.time() - t0 < a.seconds:
                r = eng.step()
                nfr += len(r.get("frames", []))
            print("    messaggi %d, aerei %d" % (nfr, len(eng.tracker.ac)))
            for ac in eng.tracker.table()[:15]:
                print("    %s %-8s quota %s ft  %s  %s kt" % (ac.icao, ac.callsign, ac.alt_ft, ("%.4f %.4f" % (ac.lat, ac.lon)) if ac.lat is not None else "-", "%.0f" % ac.speed_kt if ac.speed_kt else "-"))
        elif a.mode == "ook433":
            t0 = time.time()
            while time.time() - t0 < a.seconds:
                r = eng.step()
                for p in r.get("packets", []):
                    print("    %s T=%.0f us %d bit %s %s %s" % (p.mod, p.T_us, len(p.bits), p.hex, p.proto, p.fields))
    src.close()
    print("ESITO:", "TUTTO OK" if all(res) else "CI SONO CONTROLLI FALLITI (vedi i KO)")
    return 0 if all(res) else 1


if __name__ == "__main__":
    sys.exit(main())
