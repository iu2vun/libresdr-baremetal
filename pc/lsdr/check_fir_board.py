"""Prova sulla scheda del FIR caricato: cattura il rumore del ricevitore prima (sorgente 1, grezzo) e dopo il FIR
(sorgente 5), ne fa il rapporto degli spettri e lo confronta con la risposta del modello. Con CIC R = 1 e semibanda
escluso, il rapporto delle densita' spettrali del rumore e' |H(f)|^2. Alla fine rimette coefficienti e registri
com'erano. Serve il firmware acceso e raggiungibile.

    py check_fir_board.py                      # progetto remez 0..2 MHz / 3 MHz a 15,36 MS/s, carica, misura, ripristina
    py check_fir_board.py --file fir_4M.json --fs 30.72e6 --fp 4e6 --fstop 6e6
    py check_fir_board.py --selftest           # solo la parte di calcolo, con dati sintetici (senza scheda)"""
from __future__ import annotations

import argparse
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dsp_pc as D  # noqa: E402
import fir_design as F  # noqa: E402

NFFT = 4096
CIC_RM1, CIC_SH, CIC_C = F.DSP_BASE + 0x028, F.DSP_BASE + 0x02C, F.DSP_BASE + 0x030


def spectra_ratio(raw, filt, fs, nfft=NFFT):
    """Rapporto (dB) tra gli spettri medi di filt e raw, e asse delle frequenze (centrato)."""
    pr, _ = D.spectrum(raw, nfft, "hann", 0.5, "avg")
    pf, _ = D.spectrum(filt, nfft, "hann", 0.5, "avg")
    return pf - pr, D.freq_axis(nfft, fs, 0.0)


def compare(raw, filt, fs, hq, nfft=NFFT):
    """Confronta il rapporto misurato con il modello. Restituisce un dizionario di misure."""
    meas, f = spectra_ratio(raw, filt, fs, nfft)
    mod = F.db(F.fir_amp(hq, np.abs(f), fs))
    ok = mod > -40.0                                            # dove il modello sta sopra il pavimento di misura
    err = meas[ok] - mod[ok]
    stop = mod < -60.0
    return {"f": f, "meas": meas, "model": mod, "n_bins": int(ok.sum()), "err_mean": float(np.mean(np.abs(err))),
            "err_max": float(np.max(np.abs(err))), "err_bias": float(np.mean(err)),
            "stop_floor_db": float(np.median(meas[stop])) if stop.any() else float("nan")}


def table(c, fs, rows=17):
    L = ["  f [MHz]    misurato [dB]   modello [dB]   differenza"]
    for fq in np.linspace(0, fs / 2, rows):
        k = int(np.argmin(np.abs(np.abs(c["f"]) - fq)))
        sl = slice(max(0, k - 3), k + 4)
        m, md = float(np.mean(c["meas"][sl])), float(np.mean(c["model"][sl]))
        L.append("  %7.3f   %12.2f   %12.2f   %9.2f" % (fq / 1e6, m, md, m - md))
    return "\n".join(L)


def capture(sdr, src, nsamp, shift, timeout=10.0):
    import lsdr_net
    rx = lsdr_net.StreamRx(decode=True)
    sdr.stream_start(rx.port, src=src, fmt=lsdr_net.IQ_16, shift=shift, log2w=10, trace_decim=0)
    chunks, got, t0 = [], 0, time.time()
    try:
        while got < nsamp and time.time() - t0 < timeout:
            for p in rx.poll(0.05):
                if p["type"] == lsdr_net.PKT_IQ:
                    chunks.append(p["iq"])
                    got += len(p["iq"])
    finally:
        sdr.stream_stop()
        rx.poll(0.2)
    par = rx.parser
    good = rx.lost_dgrams == 0 and par.seq_err == 0 and par.gap_err == 0 and par.lost_iq == 0
    rx.close()
    if got < nsamp:
        raise IOError("catturati solo %d campioni su %d dalla sorgente %d" % (got, nsamp, src))
    return np.concatenate(chunks)[:nsamp], good


def selftest() -> int:
    fs = 15.36e6
    hq = F.quantize(F.design(fs, 1, 2e6, 3e6, "remez")[0])
    rng = np.random.default_rng(3)
    n = 1 << 22
    raw = np.rint(3000 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))).astype(np.int64)
    fi, _ = F.fir_model(raw.real.astype(np.int64), hq)
    fq, _ = F.fir_model(raw.imag.astype(np.int64), hq)
    # una seconda cattura indipendente del rumore, come sulla scheda (filtrata, ma non e' la stessa realizzazione)
    raw2 = np.rint(3000 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))).astype(np.int64)
    fi, _ = F.fir_model(raw2.real, hq)
    fq, _ = F.fir_model(raw2.imag, hq)
    filt = (fi + 1j * fq).astype(np.complex64)
    c = compare(raw.astype(np.complex64), filt, fs, hq)
    print(table(c, fs))
    print("bin confrontati %d, errore medio %.3f dB, massimo %.3f dB, polarizzazione %.3f dB" %
          (c["n_bins"], c["err_mean"], c["err_max"], c["err_bias"]))
    ok = c["err_mean"] < 0.2 and c["err_max"] < 0.8 and abs(c["err_bias"]) < 0.05
    # un filtro sbagliato (coefficienti in ordine inverso) deve essere riconosciuto
    bad = hq[::-1].copy()
    fi, _ = F.fir_model(raw2.real, bad)
    fq, _ = F.fir_model(raw2.imag, bad)
    cb = compare(raw.astype(np.complex64), (fi + 1j * fq).astype(np.complex64), fs, hq)
    print("filtro con coefficienti invertiti: errore massimo %.1f dB (deve essere grande)" % cb["err_max"])
    ok = ok and cb["err_max"] > 10
    print("ESITO selftest:", "OK" if ok else "FALLITO")
    return 0 if ok else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--ip", default="192.168.50.2")
    p.add_argument("--fs", type=float, default=15.36e6, help="frequenza di campionamento da impostare (Hz)")
    p.add_argument("--fp", type=float, default=2e6)
    p.add_argument("--fstop", type=float, default=3e6)
    p.add_argument("--file", help="file JSON dei coefficienti (altrimenti progetta un remez)")
    p.add_argument("--shift", type=int, default=3, help="scorrimento del flusso a 16 bit (3: rumore ben risolto)")
    p.add_argument("--nsamp", type=int, default=1 << 22)
    p.add_argument("--keep-rate", action="store_true", help="non cambiare la frequenza di campionamento")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args(argv)
    if a.selftest:
        return selftest()

    import lsdr_net
    sdr = lsdr_net.LibreSDR(a.ip)
    st = sdr.ad_status()
    if not st["ready"]:
        print("AD9363 non inizializzato: init...")
        sdr.ad_init()
        st = sdr.ad_status()
    if not a.keep_rate and abs(st["rx_fs_hz"] - a.fs) > 1000:
        print("frequenza di campionamento %.3f -> %.3f MS/s" % (st["rx_fs_hz"] / 1e6, a.fs / 1e6))
        sdr.set_rate(int(a.fs))
        sdr.tune()
        st = sdr.ad_status()
    fs = float(st["rx_fs_hz"])
    if fs * 4 > 100e6:
        print("ATTENZIONE: %.1f MS/s a 16 bit = %.0f MB/s: troppo per la rete, usare --fs <= 20e6" % (fs / 1e6, fs * 4 / 1e6))
        return 2
    if a.file:
        hq, _ = F.load_json(a.file)
    else:
        hq = F.quantize(F.design(fs, 1, a.fp, a.fstop, "remez")[0])
    print(F.report(hq, fs, 1, a.fp, a.fstop, hb=False).split("\n  frequenza")[0])

    old_coef = F.load_from_board(sdr)
    old = {r: sdr.rd(r) for r in (F.REG_CTRL, CIC_RM1, CIC_SH, CIC_C)}
    rc = 1
    try:
        sdr.wr(CIC_RM1, 0)                       # CIC con R = 1 e guadagno unitario: sh = 0, C = 2^17
        sdr.wr(CIC_SH, 0)
        sdr.wr(CIC_C, 1 << 17)
        sdr.wr(F.REG_CTRL, 1)                    # abilitata, semibanda escluso
        s = F.apply_to_board(sdr, hq)
        print("caricato e applicato:", s)
        print("cattura del rumore grezzo (sorgente 1) e dopo il FIR (sorgente 5), %d campioni ciascuna..." % a.nsamp)
        raw, g1 = capture(sdr, 1, a.nsamp, a.shift)
        filt, g2 = capture(sdr, 5, a.nsamp, a.shift)
        clip = int(np.sum(np.abs(raw.real) >= 32767) + np.sum(np.abs(raw.imag) >= 32767))
        print("flusso senza perdite: grezzo %s, FIR %s; campioni saturati nel grezzo: %d" % (g1, g2, clip))
        print("livello rms: grezzo %.1f, dopo FIR %.1f (unita' del flusso)" %
              (np.sqrt(np.mean(np.abs(raw) ** 2)), np.sqrt(np.mean(np.abs(filt) ** 2))))
        c = compare(raw, filt, fs, hq)
        print(table(c, fs))
        print("bin confrontati %d (modello > -40 dB): errore medio %.3f dB, massimo %.3f dB, polarizzazione %.3f dB" %
              (c["n_bins"], c["err_mean"], c["err_max"], c["err_bias"]))
        print("pavimento in banda oscura (modello < -60 dB): misurato %.1f dB (limitato da quantizzazione e rumore)" %
              c["stop_floor_db"])
        ok = g1 and g2 and clip == 0 and c["err_mean"] < 0.4 and c["err_max"] < 1.5 and abs(c["err_bias"]) < 0.2
        print("ESITO:", "OK, il FIR della scheda coincide con il modello" if ok else "DIFFERENZE (vedi sopra)")
        rc = 0 if ok else 1
    finally:
        try:
            F.apply_to_board(sdr, old_coef, apply=False)
            for r, v in old.items():
                sdr.wr(r, v)
            sdr.wr(F.REG_APPLY, 1)
            time.sleep(0.2)
            print("ripristinati coefficienti e registri precedenti")
        except Exception as e:                    # noqa: BLE001
            print("ATTENZIONE: ripristino non riuscito (%s): rieseguire apply con il file desiderato" % e)
        sdr.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())
