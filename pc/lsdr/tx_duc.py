"""Prova della DUC del PL (passo 5a): l'AD9363 trasmette dal DAC i campioni della DUC e l'RX li riceve per
dispersione interna della scheda (nessun cavo necessario).

    py tx_duc.py cw    433.5  [--nco 100] [--R 16] [--nohb] [--amp -6]
        portante a TX LO + nco (kHz): sorgente costante, il segnale esce solo dall'NCO della DUC
    py tx_duc.py noise 433.92 [--nco 0] [--R 16] [--nohb] [--nocomp] [--shift 4]
        rumore pseudo-casuale: banda piatta larga 0,8 x fs_in (0,5 senza semibanda) centrata su TX LO + nco
        (fs_in = 30,72 MHz / R / 2 con la semibanda); mostra semibanda, CIC e compensazione
    py tx_duc.py off
Opzioni comuni: --atten 30 (attenuazione TX in dB)  --ip 192.168.50.2
"""
import argparse
import sys
import time

import sa_engine as E
import tx_engine as T
from lsdr_net import LibreSDR


def main() -> None:
    ap = argparse.ArgumentParser(add_help=True, usage=__doc__)
    ap.add_argument("mode", choices=("cw", "noise", "off"))
    ap.add_argument("lo_mhz", nargs="?", type=float, default=433.5)
    ap.add_argument("--nco", type=float, default=0.0, help="spostamento NCO in kHz")
    ap.add_argument("--R", type=int, default=16)
    ap.add_argument("--nohb", action="store_true")
    ap.add_argument("--nocomp", action="store_true")
    ap.add_argument("--amp", type=float, default=-6.0, help="cw: livello in dBFS della costante")
    ap.add_argument("--shift", type=int, default=4, help="noise: ampiezza 2^(23-n)")
    ap.add_argument("--atten", type=float, default=30.0)
    ap.add_argument("--ip", default="192.168.50.2")
    a = ap.parse_args()

    sdr = LibreSDR(a.ip)
    if a.mode == "off":
        T.tx_off(sdr)
        st = sdr.ad_status()
        if st["ready"] and st["fdd"]:
            sdr.set_tx_atten(0, 89750)
        print("TX spento")
        return
    st = sdr.ad_status()
    if not st["ready"] or not st["fdd"]:
        print("Inizializzazione AD9363 in FDD e taratura LVDS (qualche secondo)...")
        sdr.ad_init(fdd=True)
        E.Analyzer(sdr).prepare(force_tune=True)
    sdr.set_tx_lo(a.lo_mhz * 1e6)
    sdr.set_tx_atten(0, int(a.atten * 1000))
    amp = int(round(32767 * 10 ** (a.amp / 20)))
    cfg = T.DucConfig(src="const" if a.mode == "cw" else "noise", const_i=amp, const_q=0, noise_shift=a.shift,
                      hb=not a.nohb, R=a.R, nco_hz=a.nco * 1e3, comp=not a.nocomp)
    r = T.apply_duc(sdr, cfg)
    time.sleep(0.2)
    s = T.duc_status(sdr)
    lo = sdr.ad_status()["tx_lo_hz"]
    print("TX LO %.6f MHz, DUC: R = %d, semibanda %s, fs_in %.3f kS/s, NCO %+.3f kHz" %
          (lo / 1e6, a.R, "si" if cfg.hb else "no", r["fs_in"] / 1e3, a.nco))
    if a.mode == "cw":
        print("portante attesa a %.6f MHz, %.1f dBFS" % ((lo + a.nco * 1e3) / 1e6, a.amp))
    else:
        bw = (0.8 if cfg.hb else 0.5) * r["fs_in"]
        print("rumore atteso in %.6f .. %.6f MHz (larghezza %.1f kHz)" %
              ((lo + a.nco * 1e3 - bw / 2) / 1e6, (lo + a.nco * 1e3 + bw / 2) / 1e6, bw / 1e3))
    print("coefficienti FIR: %s" % r["coef"])
    print("stato DUC: in funzione %s, saturazioni FIR/semibanda/CIC/mixer %d/%d/%d/%d, svuotamenti %d" %
          (s["running"], s["ovf_fir"], s["ovf_hb"], s["ovf_cic"], s["ovf_mix"], s["underruns"]))
    if s["underruns"] > 64:
        print("ATTENZIONE: svuotamenti oltre l'avvio")
        sys.exit(1)


if __name__ == "__main__":
    main()
