#!/usr/bin/env python3
"""Verifica del blocco lsdr_fft (registri, finestra, IFFT, scala d'uscita, ordine, doppio buffer, HOLD,
modo singolo, lettura centrata) contro il modello tools/fft_model.py, bit a bit.
Uso (Windows): py check_fft.py     (serve Icarus Verilog nel PATH)"""
import os, re, shutil, subprocess, sys, tempfile
import numpy as np

HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RTL = os.path.join(HW, "rtl")
sys.path.insert(0, os.path.join(HW, "tools"))
import fft_model as M
import trace_model as T


def build(work):
    vvp = os.path.join(work, "f.vvp")
    subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(HW, "sim", "tb_fft.v"),
                           os.path.join(RTL, "lsdr_fft.v"), os.path.join(RTL, "lsdr_fft_core.v"), os.path.join(RTL, "lsdr_fft_trace.v"),
                           os.path.join(HW, "sim", "xilinx_prims_sim.v")])
    return vvp


def run(vvp, work, xi, xq, L, inv=0, win=None, single=0, fsh=0, sh=0, gap=1, frames=1, hold2=0, tmode=0, tk=1, tstop=0):
    with open(os.path.join(RTL, "fin.hex"), "w") as f:
        for a, b in zip(xi, xq):
            f.write("%012X\n" % (((int(a) & 0xFFFFFF) << 24) | (int(b) & 0xFFFFFF)))
    if win is not None:
        with open(os.path.join(RTL, "win.hex"), "w") as f:
            for w in win:
                f.write("%05X\n" % w)
    out = subprocess.check_output(["vvp", vvp, "+L=%d" % L, "+inv=%d" % inv, "+win=%d" % (win is not None),
                                   "+single=%d" % single, "+fsh=%d" % fsh, "+sh=%d" % sh, "+gap=%d" % gap,
                                   "+n=%d" % len(xi), "+frames=%d" % frames, "+hold2=%d" % hold2,
                                   "+tmode=%d" % tmode, "+tk=%d" % tk, "+tstop=%d" % tstop],
                                  cwd=RTL, text=True)
    res = []
    for fn in ("fout.txt", "fout2.txt", "tout.txt", "tout2.txt"):
        p = os.path.join(RTL, fn)
        if os.path.exists(p):
            res.append(np.loadtxt(p, dtype=np.int64, ndmin=2) if fn[0] == "f" else np.loadtxt(p, dtype=np.int64))
            os.remove(p)
        else:
            res.append(None)
    kv = dict(re.findall(r"^(\w+)=(\S+)", out, re.M))
    return res, kv, out


def expect(xi, xq, L, frame, inv, win, sh, fsh):
    N = 1 << L
    x = [(int(a), int(b)) for a, b in zip(xi[frame * N:(frame + 1) * N], xq[frame * N:(frame + 1) * N])]
    X = M.fft_model(x, L, win=win, inverse=bool(inv))
    sat = False
    e = np.zeros((N, 2), dtype=np.int64)
    for k in range(N):
        kk = k ^ (N // 2) if fsh else k
        for c in range(2):
            v, s = M.out_scale(X[kk][c], sh)
            e[k, c] = v
            sat |= s
    return e, sat


def trace_expect(xi, xq, L, inv, win, sh, upto, tmode, tk, tstop):
    """tracce attese (16 bit, ordine naturale) dei blocchi 0..upto, ripartenza all'APPLY"""
    N = 1 << L
    tr = T.Trace(N)
    tr.restart(tmode, tk, bool(tstop))
    out = []
    for b in range(upto + 1):
        e, _ = expect(xi, xq, L, b, inv, win, sh, 0)
        out.append(tr.block([(int(a), int(c)) for a, c in e]))
    return out


def tcheck(tv, exp, N, fsh):
    if tv is None or exp is None or len(tv) != N:
        return False
    return all(int(tv[p]) == exp[p ^ (N // 2 if fsh else 0)] for p in range(N))


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    rng = np.random.default_rng(11)
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = build(work)
        try:
            def rnd(n, bits=24):
                h = 1 << (bits - 1)
                return rng.integers(-h, h, n), rng.integers(-h, h, n)

            def tone(n, N, k, A, noise=0):
                t = np.arange(n)
                i = np.round(A * np.cos(2 * np.pi * k * t / N) + noise * rng.standard_normal(n)).astype(np.int64)
                q = np.round(A * np.sin(2 * np.pi * k * t / N) + noise * rng.standard_normal(n)).astype(np.int64)
                return np.clip(i, -2**23, 2**23 - 1), np.clip(q, -2**23, 2**23 - 1)

            scen = [
                # nome, L, ingresso(n), opzioni
                ("N=64 rettangolare, rumore a fondo scala", 6, lambda n: rnd(n), dict(sh=0, frames=2, tmode=3, tk=4)),
                ("N=128 IFFT, spaziatura 3", 7, lambda n: rnd(n), dict(inv=1, sh=0, gap=3, frames=2, tmode=1)),
                ("N=1024 Blackman-Harris, tono + rumore", 10, lambda n: tone(n, 1024, 100.3, 6e6, 2e3),
                 dict(win="bh4", sh=4, frames=2, tmode=4, tk=3)),
                ("N=2048 Kaiser, lettura centrata", 11, lambda n: tone(n, 2048, -300.7, 3e6, 1e4),
                 dict(win="kaiser", sh=6, fsh=1, frames=1, tmode=0)),
                ("N=8192 rettangolare, scala 8", 13, lambda n: rnd(n), dict(sh=8, frames=1, tmode=3, tk=2)),
                ("N=256 modo singolo", 8, lambda n: rnd(n), dict(single=1, sh=0, tmode=2)),
                ("N=256 Hann, spaziatura casuale 2..4", 8, lambda n: rnd(n), dict(win="hann", sh=3, gap=-1, frames=2, tmode=3, tk=2, tstop=1)),
                ("N=1024 tono a fondo scala, saturazione (scala 0)", 10, lambda n: tone(n, 1024, 5, 8388000), dict(sh=0, frames=1, tmode=1)),
                ("N=512 HOLD e due letture", 9, lambda n: rnd(n), dict(sh=2, frames=2, hold2=1, gap=2, tmode=3, tk=1000)),
                ("N=4096 flat-top, IFFT, spaziatura 7", 12, lambda n: tone(n, 4096, 77, 4e6, 100),
                 dict(win="flattop", inv=1, sh=10, gap=7, frames=1)),
            ]
            for name, L, gen, o in scen:
                N = 1 << L
                nfr = 3 if o.get("single") else 40 if o.get("hold2") else 6
                xi, xq = gen(N * nfr)
                win = M.make_window(o["win"], N) if o.get("win") else None
                (d, d2, tv, tv2), kv, out = run(vvp, work, xi, xq, L, inv=o.get("inv", 0), win=win, single=o.get("single", 0),
                                       fsh=o.get("fsh", 0), sh=o.get("sh", 0), gap=o.get("gap", 1),
                                       frames=o.get("frames", 1), hold2=o.get("hold2", 0),
                                       tmode=o.get("tmode", 0), tk=o.get("tk", 1), tstop=o.get("tstop", 0))
                fr = 0 if o.get("single") else int(kv["seq"])       # blocco d'ingresso pubblicato
                e, sat = expect(xi, xq, L, fr, o.get("inv", 0), win, o.get("sh", 0), o.get("fsh", 0))
                good = d is not None and len(d) == N and np.array_equal(d, e)
                st = int(kv["status_end"], 16)
                good &= bool((st >> 4) & 1) == sat          # flag di saturazione come atteso
                if o.get("single"):
                    good &= kv.get("single_done") == "1" and kv.get("frames") == "1"
                if not good:
                    print("   stato 0x%x, saturazione attesa %s, %s" % (st, sat, {k: kv[k] for k in kv if k != "id"}))
                extra = ""
                if o.get("hold2"):
                    fr2 = int(kv["seq2"])
                    e2, _ = expect(xi, xq, L, fr2, 0, None, o.get("sh", 0), 0)
                    g2 = d2 is not None and np.array_equal(d2, e2) and fr2 > fr
                    extra = ", seconda lettura blocco %d: %s" % (fr2, "OK" if g2 else "ERRORE")
                    good &= g2
                # traccia
                tseq = int(kv["tseq"])
                texp = trace_expect(xi, xq, L, o.get("inv", 0), win, o.get("sh", 0), max(tseq, int(kv.get("tseq2", 0))),
                                    o.get("tmode", 0), o.get("tk", 1), o.get("tstop", 0))
                tg = tcheck(tv, texp[tseq], N, o.get("fsh", 0))
                if o.get("hold2"):
                    tg &= tcheck(tv2, texp[int(kv["tseq2"])], N, 0)
                tstat = int(kv["tstat"], 16)
                extra += ", traccia %s (%s, blocco %d, n=%d%s)" % ("OK" if tg else "ERRORE", T.MODE_NAMES[o.get("tmode", 0)],
                         tseq, tstat & 0xFFFF, ", stop" if (tstat >> 16) & 1 else "")
                good &= tg
                if not good and d is not None and len(d) == N and np.any(d != e):
                    bad = np.nonzero(np.any(d != e, axis=1))[0]
                    print("   differenze in %d bin, primo %d: %s atteso %s" % (len(bad), bad[0], d[bad[0]], e[bad[0]]))
                print("%-48s blocco %d  bit-exact: %s  saturazione %s%s" %
                      (name, fr, "OK" if good else "ERRORE", "si" if (st >> 4) & 1 else "no", extra))
                ok &= good
            print("ID %s CAPS %s" % (kv["id"], kv["caps"]))
            ok &= kv["id"] == "46465430" and kv["caps"] == "0000076d"
        finally:
            for fn in ("fin.hex", "win.hex"):
                p = os.path.join(RTL, fn)
                if os.path.exists(p):
                    os.remove(p)
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
