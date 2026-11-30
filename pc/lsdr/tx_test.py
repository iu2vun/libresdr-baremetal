"""Sorgente di prova interna: l'AD9363 trasmette una portante a frequenza nota e l'RX la riceve per
dispersione interna della scheda (nessun cavo, nessuna antenna necessaria).

    py tx_test.py on 433.5        portante a 433,500 MHz (TX LO, tono a 0 Hz = continua sul DAC)
    py tx_test.py on 433.5 100    tono a +100 kHz: portante a 433,600 MHz
    py tx_test.py off             TX spento (sorgente zero, attenuazione massima)

La portante pura (tono 0 Hz) e' a TX LO qualunque sia la convenzione I/Q del TX: verifica senza
ambiguita' la scala di frequenza dell'analizzatore. Il tono a +f verifica anche il verso del TX.
Chiudere prima l'analizzatore o premere Ferma: la prima volta l'AD9363 va reinizializzato in FDD.
"""
import sys

from lsdr_net import LibreSDR
import sa_engine as E

IP = "192.168.50.2"


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("on", "off"):
        print(__doc__)
        return
    sdr = LibreSDR(IP)
    ctrl = sdr.rd(E.ADIF_BASE + E.ADIF_CTRL) & ~(7 << 4)
    if sys.argv[1] == "off":
        sdr.wr(E.ADIF_BASE + E.ADIF_CTRL, ctrl)          # sorgente TX: zero
        st = sdr.ad_status()
        if st["ready"] and st["fdd"]:
            sdr.set_tx_atten(0, 89750)
            sdr.set_tx_atten(1, 89750)
        print("TX spento")
        return
    f_lo = float(sys.argv[2]) * 1e6 if len(sys.argv) > 2 else 433.5e6
    f_tone = float(sys.argv[3]) * 1e3 if len(sys.argv) > 3 else 0.0
    st = sdr.ad_status()
    if not st["ready"] or not st["fdd"]:
        print("Inizializzazione AD9363 in FDD (qualche secondo)...")
        sdr.ad_init(fdd=True)
        sdr.set_rate(E.FS_AD)
        sdr.tune()
        sdr.set_rx_bw(E.RX_BW)
        sdr.set_tx_bw(E.RX_BW)
    sdr.set_tx_lo(f_lo)
    sdr.set_tx_atten(0, 30000)                           # 30 dB: basta e avanza per la dispersione interna
    sdr.set_tx_atten(1, 89750)
    inc = int(round(f_tone / E.FS_AD * 2 ** 32)) & 0xFFFFFFFF
    sdr.wr_block(E.ADIF_BASE + E.ADIF_TONE_INC, [inc, 1500])
    sdr.wr(E.ADIF_BASE + E.ADIF_CTRL, ctrl | (1 << 4))   # sorgente TX: tono
    st = sdr.ad_status()
    print("TX LO %.6f MHz (letto %.6f), tono %+.3f kHz -> portante attesa a %.6f MHz, ENSM %d, FDD %d" %
          (f_lo / 1e6, st["tx_lo_hz"] / 1e6, f_tone / 1e3, (st["tx_lo_hz"] + f_tone) / 1e6, st["ensm"], st["fdd"]))


if __name__ == "__main__":
    main()
