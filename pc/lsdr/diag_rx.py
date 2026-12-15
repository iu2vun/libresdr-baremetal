"""Diagnostica dello streaming dopo la configurazione della catena decimata: per ogni sorgente del router mostra se
arrivano pacchetti, come cambia il contatore ts, e i registri/stato dello streaming. Non usa BoardSource.
   py diag_rx.py [--ip 192.168.50.2] [--freq 100e6]"""
import argparse
import time

import lsdr_net as N
import rx_chain as RC


def regs(sdr, tag):
    d = {n: sdr.rd(a) for n, a in (("CTRL", RC.R_CTRL), ("STATUS", RC.R_STATUS), ("RM1", RC.R_RM1), ("SH", RC.R_SH), ("C", RC.R_C), ("DST2", 0x3048))}
    print("   registri %-22s" % tag, "  ".join("%s=0x%X" % kv for kv in d.items()))


def listen(sdr, rx, src, label, shift=11, secs=1.0):
    rx.restart()
    sdr.stream_start(rx.port, src, N.IQ_12, shift, 10, True, 0)
    t0 = time.time()
    pk, bad = [], 0
    while time.time() - t0 < secs:
        try:
            pk += [p for p in rx.poll(0.05) if p["type"] == N.PKT_IQ]
        except IOError:
            bad += 1
            rx.parser.reset()
    st = sdr.stream_status()
    sdr.stream_stop()
    time.sleep(0.1)
    try:
        rx.poll(0.05)
    except IOError:
        rx.parser.reset()
    n = sum(p["nsmp"] for p in pk)
    print("   %-26s pacchetti %4d  campioni %8d  (%.0f S/s)  errori di allineamento %d" % (label, len(pk), n, n / secs, bad))
    if pk:
        print("      primo pacchetto:", {k: v for k, v in pk[0].items() if k != "raw"})
        steps = [pk[i + 1]["ts"] - pk[i]["ts"] for i in range(min(len(pk) - 1, 8))]
        print("      passi di ts tra pacchetti:", steps, " (nsmp = %d)" % pk[0]["nsmp"])
    print("      stream_status:", {k: st[k] for k in ("on", "sent", "iq_pkts", "iq_drop", "pl_pkts", "pl_status", "partial", "sync_err", "tx_full")})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--freq", type=float, default=100e6)
    a = ap.parse_args()
    sdr = N.LibreSDR(a.ip)
    st = sdr.ad_status()
    print("AD9363 pronto:", st["ready"], " fs RX %.0f Hz" % st["rx_fs_hz"])
    sdr.set_rx_lo(int(a.freq))
    rx = N.StreamRx(decode=False, raw=True)
    try:
        sdr.stream_stop()
    except Exception:
        pass
    regs(sdr, "iniziali")
    print("A) riferimento noto: sorgente 1 (RX grezzo)")
    listen(sdr, rx, N.SRC_RX1, "SRC 1 grezzo")
    for kind in ("raw", "audio"):
        plan = RC.make_plan(kind)
        print("B) piano %s: %s" % (kind, plan.describe()))
        st = RC.apply_plan(sdr, plan)
        print("   STATUS dopo APPLY:", st)
        regs(sdr, "dopo %s" % kind)
        for src, nm in ((N.SRC_OUT, "SRC 6 uscita finale"), (N.SRC_FIR, "SRC 5 uscita FIR"), (N.SRC_CIC, "SRC 4 uscita CIC")):
            listen(sdr, rx, src, nm)
            regs(sdr, "dopo %s" % nm.split()[1])
    print("C) ripristino: catena ferma (CTRL bit0 = 0) e sorgente 1")
    sdr.wr(RC.R_CTRL, sdr.rd(RC.R_CTRL) & ~1)
    regs(sdr, "catena ferma")
    listen(sdr, rx, N.SRC_RX1, "SRC 1 grezzo")
    rx.close()
    sdr.close()


if __name__ == "__main__":
    main()
