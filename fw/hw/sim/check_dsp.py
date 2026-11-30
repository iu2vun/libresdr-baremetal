#!/usr/bin/env python3
"""Verifica del blocco lsdr_dsp (registri + attraversamento di clock + DDC + memoria di cattura):
il PC (il testbench) configura via bus, applica, cattura da un punto di prelievo e rilegge la memoria;
i campioni devono coincidere bit a bit con i modelli interi della catena.
Uso (Windows): py check_dsp.py     (serve Icarus Verilog nel PATH)"""
import os, re, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
NST, NT, NHB, Q = 5, 15, 47, 16
rom = [int(l, 16) for l in open(os.path.join(RTL, "lsdr_qsin8192.mem")).read().split()]

def qsin(q, idx):
    a = (~idx & 0x1FFF) if (q & 1) else idx
    v = rom[a]
    return -v if (q >> 1) & 1 else v

def mix_model(xi, xq, inc, poff):
    n = len(xi)
    ph = (np.arange(n, dtype=np.uint64) * np.uint64(inc) + np.uint64(poff)) & np.uint64(0xFFFFFFFF)
    q = (ph >> np.uint64(30)).astype(np.int64)
    idx = ((ph >> np.uint64(17)) & np.uint64(0x1FFF)).astype(np.int64)
    s = np.array([qsin(int(a), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    c = np.array([qsin(int((a + 1) & 3), int(b)) for a, b in zip(q, idx)], dtype=np.int64)
    return (xi * c + xq * s + 32) >> 6, (xq * c - xi * s + 32) >> 6

def cic_cfg(R, g=0):
    Gt = R ** NST
    ceil_l = (Gt - 1).bit_length() if Gt > 1 else 0
    sh = ceil_l - g
    C = min(((1 << (ceil_l + 17)) + Gt // 2) // Gt, (1 << 18) - 1)
    return R - 1, sh, C

def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v

def sat24(v):
    return max(-(1 << 23), min((1 << 23) - 1, v))

def cic_model(x, R, sh, C):
    M = 1 << 96
    acc = [0] * NST; prev = [0] * NST; cnt = 0; out = []
    for xv in x:
        s = int(xv)
        for k in range(NST):
            acc[k] = (acc[k] + s) % M
            s = acc[k]
        if cnt == R - 1:
            cnt = 0
            d = acc[NST - 1]
            for k in range(NST):
                nd = (d - prev[k]) % M
                prev[k] = d
                d = nd
            w = (sx(d, 96) << 8) >> sh
            w = max(-(1 << 31), min((1 << 31) - 1, w))
            out.append(sat24((w * C + (1 << 24)) >> 25))
        else:
            cnt += 1
    return np.array(out, dtype=np.int64)

def fir_model(x, ci):
    xo = [int(v) for v in x]
    out = []
    for n in range(len(xo)):
        s = sum(int(ci[k]) * xo[n - k] for k in range(len(ci)) if n - k >= 0)
        out.append(sat24((s + (1 << (Q - 1))) >> Q))
    return np.array(out, dtype=np.int64)

def load_hb():
    txt = open(os.path.join(RTL, "lsdr_dsp_hb_coef.vh")).read()
    ev = {int(a): int(b) for a, b in re.findall(r"(\d+):\s*hbc\s*=\s*(-?\d+);", txt)}
    h = np.zeros(NHB, dtype=np.int64)
    for j, v in ev.items():
        h[2 * j] = v; h[NHB - 1 - 2 * j] = v
    h[(NHB - 1) // 2] = 32768
    return h

def hb_model(x, h):
    xo = [int(v) for v in x]
    out = []
    for n in range(1, len(xo), 2):
        s = sum(int(h[k]) * xo[n - k] for k in range(NHB) if n - k >= 0)
        out.append(sat24((s + (1 << (Q - 1))) >> Q))
    return np.array(out, dtype=np.int64)

def design_comp(ntaps, fp, nst=5, fstop_w=0.02):
    hh = (ntaps - 1) // 2
    f = np.linspace(0, 0.5, 2001)
    sinc = np.sinc(f) ** nst
    des = np.where(f <= fp, 1.0 / sinc, 1.0 / np.sinc(fp) ** nst)
    w = np.where(f <= fp, 1.0, fstop_w)
    A = np.column_stack([np.ones_like(f)] + [2 * np.cos(2 * np.pi * f * k) for k in range(1, hh + 1)])
    sol = np.linalg.lstsq(A * w[:, None], des * w, rcond=None)[0]
    return np.round(np.concatenate([sol[:0:-1], sol]) * (1 << Q)).astype(np.int64)

def stage_model(xi, xq, inc, poff, R, g, ci, hb_on, hb, src):
    mi, mq = mix_model(xi, xq, inc, poff)
    if src == 3:
        return mi, mq
    rm1, sh, C = cic_cfg(R, g)
    res = []
    for ch in (mi, mq):
        y = cic_model(ch, R, sh, C)
        if src >= 2:
            res.append(y); continue
        y = fir_model(y, ci)
        if src == 1 or not hb_on:
            res.append(y); continue
        res.append(hb_model(y, hb))
    return res[0], res[1]

# punto di prelievo del modello (0 finale, 1 FIR, 2 CIC, 3 mixer) -> sorgente del router
ROUTE = {0: 6, 1: 5, 2: 4, 3: 3}

def run(xi, xq, inc, poff, R, g, ci, hb_on, ch, en, src, length, gap, rsrc=None, src2=None, len2=0):
    """src: punto del modello (0..3); rsrc: sorgente del router se diversa da ROUTE[src]"""
    rsrc = ROUTE[src] if rsrc is None else rsrc
    rm1, sh, C = cic_cfg(R, g)
    with open(os.path.join(RTL, "in.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%06X\n" % (((int(a) & 0xFFF) << 12) | (int(b) & 0xFFF)))
    with open(os.path.join(RTL, "coef.hex"), "w") as f:
        for c in ci:
            f.write("%05X\n" % (int(c) & 0x3FFFF))
    srcs = ["lsdr_dsp.v", "lsdr_route.v", "lsdr_fft.v", "lsdr_fft_core.v", "lsdr_fft_trace.v", "lsdr_stream.v", "lsdr_dsp_ddc.v", "lsdr_dsp_mix.v", "lsdr_dsp_nco.v", "lsdr_dsp_cic.v",
            "lsdr_dsp_fir.v", "lsdr_dsp_hb.v"]
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-I", RTL, "-o", vvp, os.path.join(HW, "sim", "tb_dsp.v")]
                              + [os.path.join(RTL, s) for s in srcs] + [os.path.join(HW, "sim", "xilinx_prims_sim.v")])
        out = subprocess.check_output(
            ["vvp", vvp, "+inc=%d" % inc, "+poff=%d" % poff, "+rm1=%d" % rm1, "+sh=%d" % sh, "+c=%d" % C,
             "+hb=%d" % int(hb_on), "+ch=%d" % ch, "+en=%d" % en, "+src=%d" % rsrc, "+len=%d" % length,
             "+gap=%d" % gap, "+ncoef=%d" % len(ci), "+n=%d" % len(xi),
             "+src2=%d" % (99 if src2 is None else src2), "+len2=%d" % len2], cwd=RTL, text=True)
        res = []
        for fn in ("out.txt", "out2.txt"):
            p = os.path.join(RTL, fn)
            if not os.path.exists(p):
                res.append(np.zeros((0, 2), dtype=np.int64)); continue
            shutil.move(p, os.path.join(work, fn))
            q = os.path.join(work, fn)
            res.append(np.loadtxt(q, dtype=np.int64, ndmin=2) if os.path.getsize(q) else np.zeros((0, 2), dtype=np.int64))
    kv = dict(re.findall(r"^(\w+)=(\S+)", out, re.M))
    if len2:
        return res[0], kv, out, res[1]
    return res[0], kv, out

def main():
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(9)
    hb = load_hb()
    comp = design_comp(NT, 0.2)
    ok = True
    try:
        def tone(n, f, A):
            t = np.arange(n)
            return (np.round(A * np.cos(2 * np.pi * f * t)).astype(np.int64),
                    np.round(A * np.sin(2 * np.pi * f * t)).astype(np.int64))
        scen = [
            # nome, ingresso, inc, poff, R, g, coefs, hb, ch, src, lunghezza, gap
            ("uscita finale, R=8, semibanda", tone(3000, 0.123, 1800), 0x1F9DB22D, 0, 8, 0, comp, True, 0, 0, 100, 3),
            # CTRL[2] = 1 (era CH2) deve essere ignorato: ingresso sempre CH1 (PL 4.15)
            ("uscita FIR, R=5, coef. casuali, CTRL[2] ignorato", (rng.integers(-2048, 2048, 2500), rng.integers(-2048, 2048, 2500)),
             0x0A3D70A4, 999, 5, 0, rng.integers(-40000, 40000, NT), True, 1, 1, 200, 1),
            ("uscita CIC, R=37, g=1", (rng.integers(-2048, 2048, 2400), rng.integers(-2048, 2048, 2400)),
             0x55555555, 7, 37, 1, comp, True, 0, 2, 50, 2),
            ("uscita mixer", (rng.integers(-2048, 2048, 600), rng.integers(-2048, 2048, 600)),
             0x12345678, 0, 8, 0, comp, True, 0, 3, 500, 1),
            ("uscita finale senza semibanda", tone(1500, 0.05, 1500), 0x0CCCCCCD, 0, 6, 0, comp, False, 0, 0, 120, 3),
        ]
        for name, (xi, xq), inc, poff, R, g, ci, hb_on, ch, src, length, gap in scen:
            d, kv, out = run(xi, xq, inc, poff, R, g, ci, hb_on, ch, 1, src, length, gap)
            mi, mq = stage_model(xi, xq, inc, poff, R, g, ci, hb_on, hb, src)
            good = len(d) == length and np.array_equal(d[:, 0], mi[:length]) and np.array_equal(d[:, 1], mq[:length])
            run_ok = kv.get("status_end", "0").endswith(("1", "3", "5", "7", "9", "b", "d", "f"))
            print("%-48s campioni %4d  bit-exact: %s  catena in funzione: %s" %
                  (name, len(d), "OK" if good else "ERRORE", "si" if run_ok else "NO"))
            ok &= good and run_ok
        # ---- router ----
        # RX grezzo: x2048 (sola sorgente 1; la 2, era CH2, non esiste piu')
        xi = rng.integers(-2048, 2048, 400); xq = rng.integers(-2048, 2048, 400)
        for rs, name in ((1, "router: RX CH1 grezzo x2048"),):
            d, kr, out = run(xi, xq, 0x10000000, 0, 4, 0, comp, True, 0, 1, 0, 300, 3, rsrc=rs)
            ei, eq = (xi, xq) if rs == 1 else (xq, xi)
            good = len(d) == 300 and np.array_equal(d[:, 0], ei[:300] * 2048) and np.array_equal(d[:, 1], eq[:300] * 2048)
            print("%-48s campioni %4d  bit-exact: %s" % (name, len(d), "OK" if good else "ERRORE"))
            ok &= good
        # sorgente 0 e indice non presente: destinazione ferma, la cattura non termina
        for rs in (0, 2, 9):
            d, kr, out = run(xi[:200], xq[:200], 0, 0, 4, 0, comp, True, 0, 1, 0, 10, 3, rsrc=rs)
            stop = "NOTE" in out and len(d) == 0
            print("router: sorgente %-2d -> destinazione ferma: %s" % (rs, "OK" if stop else "ERRORE"))
            ok &= stop
        # cambio di sorgente con catena e flusso in corsa: la seconda cattura deve essere un tratto
        # contiguo dell'uscita della nuova sorgente, senza campioni della precedente
        xi = rng.integers(-2048, 2048, 6000); xq = rng.integers(-2048, 2048, 6000)
        for (s1, s2, name) in ((0, 3, "cambio finale -> mixer"), (3, 2, "cambio mixer -> CIC"),
                               (2, 1, "cambio CIC -> FIR")):
            d, kr, out, d2 = run(xi, xq, 0x0A3D70A4, 0, 5, 0, comp, True, 0, 1, s1, 40, 2,
                                 src2=ROUTE[s2], len2=60)
            m1i, m1q = stage_model(xi, xq, 0x0A3D70A4, 0, 5, 0, comp, True, hb, s1)
            m2i, m2q = stage_model(xi, xq, 0x0A3D70A4, 0, 5, 0, comp, True, hb, s2)
            g1 = len(d) == 40 and np.array_equal(d[:, 0], m1i[:40]) and np.array_equal(d[:, 1], m1q[:40])
            pos = -1
            if len(d2) == 60:
                for p in range(0, len(m2i) - 59):
                    if m2i[p] == d2[0, 0] and np.array_equal(d2[:, 0], m2i[p:p + 60]) and np.array_equal(d2[:, 1], m2q[p:p + 60]):
                        pos = p; break
            print("router: %-40s 1a cattura %s, 2a contigua dal campione %d: %s" %
                  (name, "OK" if g1 else "ERRORE", pos, "OK" if pos >= 0 else "ERRORE"))
            ok &= g1 and pos >= 0
        # registri del router e versione DSP
        print("DSP VERSION %s; router ID %s CAPS %s SRC_PRESENT %s DST_PRESENT %s; DST_SEL_0 al reset %s; "
              "DST_SEL_7 scritto 17 riletto %s" % (kr["dspver"], kr["rid"], kr["rcaps"], kr["srcp"], kr["dstp"],
                                                   kr["sel0_reset"], kr["sel7"]))
        ok &= (kr["dspver"] == "00000003" and kr["rid"] == "52545230" and kr["rcaps"] == "00000707"
               and kr["srcp"] == "0000007b" and kr["dstp"] == "00000007" and kr["sel0_reset"] == "6"
               and kr["sel7"] == "17")
        # registri e identificazione
        ok &= kv["id"] == "44535030"
        caps = int(kv["caps"], 16)
        print("ID %s, CAPS %08x (tap FIR %d, semibanda %d, log2 profondita' %d, stadi CIC %d)" %
              (kv["id"], caps, caps & 255, (caps >> 8) & 1, (caps >> 16) & 255, caps >> 24))
        ok &= (caps & 255) == NT and ((caps >> 16) & 255) == 13 and (caps >> 24) == NST
        # lettura dei coefficienti scritti e di CAP_LEN
        print("coef[1] riletto: %s (scritto %d); CAP_LEN riletto: %s (scritto 120)" % (kv["coef1"], comp[1], kv["len"]))
        ok &= int(kv["coef1"]) == comp[1] and int(kv["len"]) == 120
        # catena abilitata = 0: non parte
        d, kv, out = run(*tone(800, 0.1, 1500), 0x10000000, 0, 4, 0, comp, True, 0, 0, 0, 20, 3)
        stat = int(kv["status_after_apply"], 16)
        print("catena disabilitata: STATUS dopo APPLY = 0x%x (bit0 in funzione = %d), cattura non completata: %s" %
              (stat, stat & 1, "si" if "NOTE" in out else "NO"))
        ok &= (stat & 1) == 0 and "NOTE" in out
        # saturazione sticky: R=2 con guadagno +5 bit e ingresso grande
        xi = rng.integers(-2048, 2048, 400); xq = rng.integers(-2048, 2048, 400)
        d, kv, out = run(xi, xq, 0, 0, 2, 5, comp, True, 0, 1, 0, 60, 3)
        st = int(kv["status_end"], 16)
        print("saturazione: STATUS = 0x%x (bit CIC = %d)" % (st, (st >> 2) & 1))
        ok &= ((st >> 2) & 1) == 1
    finally:
        for fn in ("in.hex", "coef.hex"):
            p = os.path.join(RTL, fn)
            if os.path.exists(p):
                os.remove(p)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)

main()
