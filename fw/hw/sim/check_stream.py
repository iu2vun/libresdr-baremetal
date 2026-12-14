#!/usr/bin/env python3
"""Verifica di lsdr_stream VERSION 3 (streaming I/Q in DDR, PL 0.5): formati 8, 12 (impacchettato, 3 byte per
campione), 16 e 32 bit con scorrimento, arrotondamento e saturazione; pacchetti e intestazioni; continuita' dei
campioni; buffer pieno (perdite contate e riportate); ritmo massimo a 38,4 MS/s (l_clk 76,8 MHz, un campione ogni
2 cicli); burst AXI entro 4 KB e dentro il buffer.
Uso (Windows): py check_stream.py     (serve Icarus Verilog nel PATH)"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
SIM = os.path.join(HW, "sim")
BITS = {0: 8, 1: 16, 2: 32, 3: 12}


def fmt_sample(x, fmt, sh):
    if fmt == 2:
        return x
    r = (x + ((1 << (sh - 1)) if sh else 0)) >> sh
    lim = (1 << (BITS[fmt] - 1)) - 1
    return max(-lim - 1, min(lim, r))


def s(v, b):
    v &= (1 << b) - 1
    return v - (1 << b) if v >> (b - 1) else v


def unpack_iq(words, fmt):
    """Parole da 64 bit di un pacchetto -> lista di (I, Q)."""
    if fmt == 3:
        raw = b"".join(int(w).to_bytes(8, "little") for w in words)
        out = []
        for k in range(len(raw) // 3):
            v = int.from_bytes(raw[3 * k:3 * k + 3], "little")
            out.append((s(v, 12), s(v >> 12, 12)))
        return out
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


def geometry(fmt, lw):
    """(parole di dati, campioni) per pacchetto."""
    if fmt == 3:
        return 3 << (lw - 2), 2 << lw
    return 1 << lw, (1 << lw) * {0: 4, 1: 2, 2: 1}[fmt]


def run(vvp, fmt, sh, lw, niq, gap, cper, cstop=(-1, -1), seed=0, nodrop=False, rnd=1, raw=False, lclk=6510):
    rng = np.random.default_rng(seed)
    if raw:          # sorgente grezza dell'ADC a 12 bit (x2048), come esce dal router
        xi = rng.integers(-2048, 2048, niq).astype(np.int64) * 2048
        xq = rng.integers(-2048, 2048, niq).astype(np.int64) * 2048
    else:
        a = 2.0 ** rng.uniform(0, 23.5, niq)
        xi = np.clip(np.round(a * rng.standard_normal(niq)), -2**23, 2**23 - 1).astype(np.int64)
        xq = np.clip(np.round(a * rng.standard_normal(niq)), -2**23, 2**23 - 1).astype(np.int64)
        if niq >= 4:
            xi[:4] = [2**23 - 1, -2**23, 0, -1]
    with tempfile.TemporaryDirectory() as work:
        with open(os.path.join(work, "iqin.hex"), "w") as f:
            for p, q in zip(xi, xq):
                f.write("%012X\n" % (((int(p) & 0xFFFFFF) << 24) | (int(q) & 0xFFFFFF)))
        out = subprocess.check_output(["vvp", vvp] + ["+%s=%d" % kv for kv in dict(
            fmt=fmt, sh=sh, lw=lw, niq=niq, gap=gap, cper=cper, cstop0=cstop[0], cstop1=cstop[1], rnd=rnd,
            lclk=lclk).items()], cwd=work, text=True)
        words = [int(l, 16) for l in open(os.path.join(work, "sout.txt")) if l.strip()]
    kv = dict(re.findall(r"(\w+)=(\S+)", out))
    errs = []
    if int(kv["axerr"]):
        errs.append("errori AXI")
    if int(kv["status"], 16) & 4:
        errs.append("errore AXI segnalato")
    if kv["ver"] != "00000003" or kv["caps"] != "001ca6f1":
        errs.append("VERSION %s CAPS %s" % (kv["ver"], kv["caps"]))
    pos, seq, n_iq, d_iq = 0, 0, 0, 0
    nw, spp = geometry(fmt, lw)
    next_ts = 0
    while pos < len(words) and not errs:
        w0 = words[pos]
        if w0 & 0xFFFF != 0x534C:
            errs.append("intestazione non valida alla parola %d" % pos)
            break
        typ, flg, lb = (w0 >> 16) & 0xFF, (w0 >> 24) & 0xFF, w0 >> 32
        w1, w2, w3 = words[pos + 1], words[pos + 2], words[pos + 3]
        if w1 & 0xFFFFFFFF != seq:
            errs.append("sequenza %d invece di %d" % (w1 & 0xFFFFFFFF, seq))
            break
        drops = w1 >> 32
        if bool(flg & 1) != (drops > 0):
            errs.append("flag di perdita")
            break
        if typ != 1:
            errs.append("tipo %d" % typ)
            break
        pay = words[pos + 4: pos + lb // 8]
        if (w3 & 0xFF, (w3 >> 8) & 0xFF, (w3 >> 24) & 0xF, w3 >> 32) != (fmt, sh, lw, spp) or lb != 32 + 8 * nw:
            errs.append("intestazione I/Q %x, lunghezza %d" % (w3, lb))
            break
        ts = w2
        if ts != next_ts + drops * spp:
            errs.append("I/Q: indice %d atteso %d (+%d persi)" % (ts, next_ts, drops))
            break
        got = unpack_iq(pay, fmt)
        exp = [(fmt_sample(int(xi[k]), fmt, sh), fmt_sample(int(xq[k]), fmt, sh)) for k in range(ts, ts + spp)]
        if got != exp:
            k = next(i for i in range(spp) if got[i] != exp[i])
            errs.append("I/Q: campione %d = %s atteso %s" % (ts + k, got[k], exp[k]))
            break
        next_ts = ts + spp
        n_iq += 1
        d_iq += drops
        pos += lb // 8
        seq += 1
    if not errs:
        if seq != int(kv["pkts"]) or n_iq != int(kv["iq_pkts"]):
            errs.append("contatori pacchetti %s" % kv)
        if not (niq // spp - 2 <= n_iq + int(kv["iq_drop"]) <= niq // spp):
            errs.append("pacchetti I/Q: scritti %d + persi %s su %d" % (n_iq, kv["iq_drop"], niq // spp))
        if nodrop and (int(kv["iq_drop"]) or n_iq != niq // spp):
            errs.append("perdite non attese")
        if d_iq > int(kv["iq_drop"]):
            errs.append("perdite riportate %d, contatore %s" % (d_iq, kv["iq_drop"]))
    return errs, n_iq, int(kv["iq_drop"])


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "s.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(SIM, "tb_stream.v"),
                               os.path.join(RTL, "lsdr_stream.v")])
        scen = [
            ("I/Q 12 bit grezzi (sh=11), ritmo massimo 38,4 MS/s",
             dict(fmt=3, sh=11, lw=10, niq=40960, gap=1, rnd=0, cper=150, raw=True, nodrop=True)),
            ("I/Q 12 bit sh=8 (saturazione), pacchetti minimi", dict(fmt=3, sh=8, lw=6, niq=6000, gap=1, cper=150)),
            ("I/Q 12 bit, buffer pieno: consumatore fermo", dict(fmt=3, sh=11, lw=8, niq=40960, gap=1, cper=100,
                                                                 cstop=(3000, 120000))),
            ("I/Q 12 bit, 6 KB per pacchetto, giro del buffer", dict(fmt=3, sh=12, lw=10, niq=65536, gap=1, cper=400)),
            ("I/Q 16 bit sh=8", dict(fmt=1, sh=8, lw=6, niq=4096, gap=3, cper=150)),
            ("I/Q 8 bit sh=16 (saturazione)", dict(fmt=0, sh=16, lw=7, niq=8192, gap=1, cper=150)),
            ("I/Q 32 bit, pacchetti da 1 KB", dict(fmt=2, sh=0, lw=7, niq=2048, gap=2, cper=150)),
            ("I/Q 16 bit sh=0 (saturazione)", dict(fmt=1, sh=0, lw=6, niq=2048, gap=1, cper=150)),
            ("I/Q 8 bit, 8 KB per pacchetto, giro del buffer", dict(fmt=0, sh=10, lw=10, niq=65536, gap=1, cper=400)),
            # 245 MB/s in DDR: con pacchetti da 4 KB lo slave AXI del testbench (25% di attese, un burst alla volta)
            # non regge il ritmo; con 8 KB (configurazione provata su scheda a 246,7 MB/s) nessuna perdita
            ("I/Q 16 bit a 61,44 MS/s (l_clk 122,88 MHz), 8 KB", dict(fmt=1, sh=11, lw=10, niq=20000, gap=1, rnd=0,
                                                                     cper=150, raw=True, lclk=4069, nodrop=True)),
            ("I/Q 12 bit a 61,44 MS/s (l_clk 122,88 MHz)", dict(fmt=3, sh=11, lw=10, niq=20000, gap=1, rnd=0, cper=150,
                                                               raw=True, lclk=4069, nodrop=True)),
        ]
        for i, (name, o) in enumerate(scen):
            errs, n_iq, d_iq = run(vvp, seed=i + 1, **o)
            print("%-52s %4d pacchetti (persi %3d): %s" %
                  (name, n_iq, d_iq, "OK" if not errs else "ERRORE: " + "; ".join(errs)))
            ok &= not errs
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
