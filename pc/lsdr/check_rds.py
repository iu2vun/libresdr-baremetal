"""Prova della decodifica RDS: stazione FM sintetica con RDS, scostata sul flusso, con rumore e errore di frequenza."""
import sys
import numpy as np

import rds_core as R
import rds_gen as G


def main(sim=True):
    ok = True

    def chk(name, cond, det=""):
        nonlocal ok
        ok &= bool(cond)
        print("%-62s %s %s" % (name, "OK" if cond else "KO", det))

    # sindromi: gli offset si ritrovano
    for k, off in R.OFFSETS.items():
        w = (0x1234 << 10) | R.block_check(0x1234, off)
        chk("sindrome blocco %s" % k, R.syndrome(w) == off)

    fs = 960e3
    for snr_db, lo_err in ((40.0, 0.0), (25.0, 300.0), (18.0, -500.0)):
        st = G.RdsStation(fs, rt="Tornado Laboratori - ricevitore TornadoSDR")
        dec = R.RdsDecoder(fs)
        rng = np.random.default_rng(1)
        off = 250e3 + lo_err
        n_blk = int(0.1 * fs)
        t_i = 0
        for blk in range(120):                                   # 12 s
            x = st.iq(n_blk)
            n = np.arange(t_i, t_i + n_blk)
            x = x * np.exp(2j * np.pi * off * n / fs)
            sig_p = 1.0
            noise = (rng.standard_normal(n_blk) + 1j * rng.standard_normal(n_blk)) * np.sqrt(sig_p / 2 / 10 ** (snr_db / 10) * 1.0)
            x = (x + noise).astype(np.complex64)
            t_i += n_blk
            dec.process(x, 250e3)
        s = dec.state
        chk("SNR %.0f dB, errore LO %+.0f Hz: sincronismo" % (snr_db, lo_err), s.sync, "blocchi buoni %.0f %%" % s.block_ok_pct)
        chk("   PI = 5201", s.pi == 0x5201, "PI=%s" % (("%04X" % s.pi) if s.pi is not None else "-"))
        chk("   PS = TORNADO", s.ps_text == "TORNADO ", repr(s.ps_text))
        chk("   RadioText", s.rt_text == "Tornado Laboratori - ricevitore TornadoSDR", repr(s.rt_text))
        chk("   PTY 10 (POP), TP", s.pty == 10 and s.tp, "pty=%s tp=%s" % (s.pty, s.tp))
    print("\nESITO: %s" % ("TUTTO OK" if ok else "CI SONO KO"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
