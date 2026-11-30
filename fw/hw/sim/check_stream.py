#!/usr/bin/env python3
"""Verifica di lsdr_stream (streaming in DDR): formati I/Q 8/16/32 bit con scorrimento, arrotondamento e
saturazione, pacchetti e intestazioni, continuita' dei campioni, tracce in ordine naturale, decimazione,
buffer pieno (perdite contate e riportate), burst AXI entro 4 KB e dentro il buffer.
Uso (Windows): py check_stream.py"""
import os, sys, shutil, subprocess, tempfile, re
import numpy as np
HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
SIM = os.path.join(HW, "sim")


def fmt_sample(x, fmt, sh):
    if fmt == 2:
        return x
    r = (x + ((1 << (sh - 1)) if sh else 0)) >> sh
    lim = 127 if fmt == 0 else 32767
    return max(-lim - 1, min(lim, r))


def s(v, b):
    v &= (1 << b) - 1
    return v - (1 << b) if v >> (b - 1) else v


def unpack_iq(words, fmt):
    out = []
    for w in words:
        if fmt == 0:
            for k in range(4):
                out.append((s(w >> (16 * k), 8), s(w >> (16 * k + 8), 8)))
        elif fmt == 1:
            for k in range(2):
                out.append((s(w >> (32 * k), 16), s(w >> (32 * k + 16), 16)))
        else:
            out.append((s(w, 32), s(w >> 32, 32)))
    return out


def run(vvp, fmt, sh, lw, iq, tr, m, L, ntr, niq, gap, cper, cstop=(-1, -1), seed=0, nodrop=False, tsp=0, tpm=40):
    rng = np.random.default_rng(seed)
    a = 2.0 ** rng.uniform(0, 23.5, niq)
    xi = np.clip(np.round(a * rng.standard_normal(niq)), -2**23, 2**23 - 1).astype(np.int64)
    xq = np.clip(np.round(a * rng.standard_normal(niq)), -2**23, 2**23 - 1).astype(np.int64)
    if niq >= 4:
        xi[:4] = [2**23 - 1, -2**23, 0, -1]
    N = 1 << L
    trv = rng.integers(0, 65536, ntr * N)
    with open(os.path.join(RTL, "iqin.hex"), "w") as f:
        for p, q in zip(xi, xq):
            f.write("%012X\n" % (((int(p) & 0xFFFFFF) << 24) | (int(q) & 0xFFFFFF)))
    with open(os.path.join(RTL, "trin.hex"), "w") as f:
        for v in trv:
            f.write("%04X\n" % v)
    out = subprocess.check_output(["vvp", vvp] + ["+%s=%d" % kv for kv in dict(
        fmt=fmt, sh=sh, lw=lw, iq=iq, tr=tr, m=m, L=L, ntr=ntr, niq=niq, gap=gap, cper=cper,
        cstop0=cstop[0], cstop1=cstop[1], tsp=tsp, tpm=tpm).items()], cwd=RTL, text=True)
    kv = dict(re.findall(r"(\w+)=(\S+)", out))
    words = [int(l, 16) for l in open(os.path.join(RTL, "sout.txt")) if l.strip()]
    for fn in ("iqin.hex", "trin.hex", "sout.txt"):
        os.remove(os.path.join(RTL, fn))
    errs = []
    if int(kv["axerr"]):
        errs.append("errori AXI")
    if kv["status"][-1] in "4567cdef" and int(kv["status"], 16) & 4:
        errs.append("errore AXI segnalato")
    # analisi del flusso
    pos, seq, n_iq, n_tr, d_iq, d_tr = 0, 0, 0, 0, 0, 0
    spp = (1 << lw) * (4 if fmt == 0 else 2 if fmt == 1 else 1)
    next_ts, next_blk = 0, m - 1
    while pos < len(words) and not errs:
        w0 = words[pos]
        if w0 & 0xFFFF != 0x534C:
            errs.append("intestazione non valida alla parola %d" % pos); break
        typ, flg, lb = (w0 >> 16) & 0xFF, (w0 >> 24) & 0xFF, w0 >> 32
        w1, w2, w3 = words[pos + 1], words[pos + 2], words[pos + 3]
        if w1 & 0xFFFFFFFF != seq:
            errs.append("sequenza %d invece di %d" % (w1 & 0xFFFFFFFF, seq)); break
        drops = w1 >> 32
        if bool(flg & 1) != (drops > 0):
            errs.append("flag di perdita"); break
        pay = words[pos + 4: pos + lb // 8]
        if typ == 1:
            if (w3 & 0xFF, (w3 >> 8) & 0xFF, (w3 >> 24) & 0xF, w3 >> 32) != (fmt, sh, lw, spp) or lb != 32 + 8 * (1 << lw):
                errs.append("intestazione I/Q %x" % w3); break
            ts = w2
            if ts != next_ts + drops * spp:
                errs.append("I/Q: indice %d atteso %d (+%d persi)" % (ts, next_ts, drops)); break
            got = unpack_iq(pay, fmt)
            exp = [(fmt_sample(int(xi[k]), fmt, sh), fmt_sample(int(xq[k]), fmt, sh)) for k in range(ts, ts + spp)]
            if got != exp:
                k = next(i for i in range(spp) if got[i] != exp[i])
                errs.append("I/Q: campione %d = %s atteso %s" % (ts + k, got[k], exp[k])); break
            next_ts = ts + spp
            n_iq += 1; d_iq += drops
        elif typ == 2:
            blk, n = w2 & 0xFFFFFFFF, (w2 >> 32) & 0xFFFF
            if (w3 & 0xF, w3 >> 32) != (L, N) or lb != 32 + 2 * N:
                errs.append("intestazione traccia"); break
            if blk != next_blk + drops * m or n != blk + 1:
                errs.append("traccia: blocco %d atteso %d (+%d persi)" % (blk, next_blk, drops)); break
            vals = [(w >> (16 * k)) & 0xFFFF for w in pay for k in range(4)]
            if vals != [int(v) for v in trv[blk * N:(blk + 1) * N]]:
                errs.append("traccia %d: dati" % blk); break
            next_blk = blk + m
            n_tr += 1; d_tr += drops
        else:
            errs.append("tipo %d" % typ); break
        pos += lb // 8
        seq += 1
    # contatori e completezza
    if not errs:
        if seq != int(kv["pkts"]) or n_iq != int(kv["iq_pkts"]) or n_tr != int(kv["tr_pkts"]):
            errs.append("contatori pacchetti %s" % kv)
        if iq and (n_iq + d_iq) * spp + int(kv["iq_drop"]) * 0 > niq:
            errs.append("troppi campioni")
        # le perdite del dominio fclk dopo l'ultimo pacchetto scritto restano in attesa del pacchetto successivo
        if iq and not (niq // spp - 2 <= n_iq + int(kv["iq_drop"]) <= niq // spp):
            errs.append("pacchetti I/Q: scritti %d + persi %s su %d" % (n_iq, kv["iq_drop"], niq // spp))
        if tr and not (n_tr + int(kv["tr_drop"]) <= ntr // m and n_tr > 0):
            errs.append("tracce: scritte %d + perse %s su %d" % (n_tr, kv["tr_drop"], ntr // m))
        if nodrop and (int(kv["iq_drop"]) or int(kv["tr_drop"]) or n_iq != (niq // spp if iq else 0)
                       or n_tr != (ntr // m if tr else 0)):
            errs.append("perdite non attese")
        if d_iq != int(kv["iq_drop"]) or d_tr != int(kv["tr_drop"]):
            # le perdite dopo l'ultimo pacchetto scritto non compaiono in nessuna intestazione
            if d_iq > int(kv["iq_drop"]) or d_tr > int(kv["tr_drop"]):
                errs.append("perdite riportate %d/%d, contatori %s/%s" % (d_iq, d_tr, kv["iq_drop"], kv["tr_drop"]))
    return errs, n_iq, n_tr, int(kv["iq_drop"]), int(kv["tr_drop"])


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "s.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(SIM, "tb_stream.v"),
                               os.path.join(RTL, "lsdr_stream.v"), os.path.join(SIM, "xilinx_prims_sim.v")])
        scen = [
            ("I/Q 16 bit sh=8, tracce N=64", dict(fmt=1, sh=8, lw=6, iq=1, tr=1, m=1, L=6, ntr=12, niq=4096, gap=3, cper=150)),
            ("I/Q 8 bit sh=16 (saturazione)", dict(fmt=0, sh=16, lw=7, iq=1, tr=0, m=1, L=6, ntr=0, niq=8192, gap=1, cper=150)),
            ("I/Q 16 bit + tracce a ritmo sostenibile", dict(fmt=1, sh=6, lw=6, iq=1, tr=1, m=4, L=6, ntr=24, niq=3072,
                                                            gap=25, cper=150, nodrop=True)),
            ("I/Q 32 bit, pacchetti da 1 KB", dict(fmt=2, sh=0, lw=7, iq=1, tr=0, m=1, L=6, ntr=0, niq=2048, gap=2, cper=150)),
            ("I/Q 16 bit sh=0 (saturazione)", dict(fmt=1, sh=0, lw=6, iq=1, tr=0, m=1, L=6, ntr=0, niq=2048, gap=1, cper=150)),
            ("tracce N=1024, una ogni 3", dict(fmt=1, sh=8, lw=6, iq=0, tr=1, m=3, L=10, ntr=12, niq=0, gap=3, cper=150)),
            ("buffer pieno: consumatore fermo", dict(fmt=1, sh=4, lw=8, iq=1, tr=1, m=1, L=8, ntr=40, niq=40960, gap=1,
                                                    cper=100, cstop=(3000, 120000))),
            ("I/Q 8 bit, 8 KB per pacchetto, giro del buffer", dict(fmt=0, sh=10, lw=10, iq=1, tr=1, m=2, L=7, ntr=20,
                                                                   niq=65536, gap=1, cper=400)),
            ("tracce consecutive senza pausa (span stretto)", dict(fmt=1, sh=8, lw=6, iq=0, tr=1, m=1, L=9, ntr=10, niq=0,
                                                                  gap=3, cper=60, tsp=3, tpm=1, nodrop=True)),
            ("I/Q + tracce consecutive senza pausa", dict(fmt=0, sh=10, lw=7, iq=1, tr=1, m=1, L=8, ntr=10, niq=6000,
                                                         gap=12, cper=60, tsp=6, tpm=1, nodrop=True)),
        ]
        for i, (name, o) in enumerate(scen):
            errs, n_iq, n_tr, d_iq, d_tr = run(vvp, seed=i + 1, **o)
            print("%-48s I/Q %3d pacchetti (persi %3d), tracce %3d (perse %2d): %s" %
                  (name, n_iq, d_iq, n_tr, d_tr, "OK" if not errs else "ERRORE: " + "; ".join(errs)))
            ok &= not errs
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
