#!/usr/bin/env python3
"""Verifica dell'elaborazione delle tracce (lsdr_fft_trace) da sola contro tools/trace_model.py:
tutti i modi, medie con K piccolo e grande, stop a K, ripartenza in corsa con cambio di modo, HOLD,
spaziature diverse, valori da zero al fondo scala a 32 bit.
Uso (Windows): py check_fft_trace.py"""
import os, sys, shutil, subprocess, tempfile, re
import numpy as np
HW = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(HW, "tools"))
import trace_model as T
RTL = os.path.join(HW, "rtl")


def gen(rng, n):
    """bin con ampiezze da 0 a 2^31 (scala logaritmica), qualche zero e qualche valore estremo"""
    a = 2.0 ** rng.uniform(-1, 31, n)
    re_ = np.clip(np.round(a * rng.standard_normal(n) / 2), -2**31, 2**31 - 1).astype(np.int64)
    im_ = np.clip(np.round(a * rng.standard_normal(n) / 2), -2**31, 2**31 - 1).astype(np.int64)
    sel = rng.random(n)
    re_[sel < 0.01] = 0; im_[sel < 0.01] = 0
    re_[(sel > 0.01) & (sel < 0.015)] = -2**31
    im_[(sel > 0.012) & (sel < 0.015)] = 2**31 - 1
    return list(zip(re_.tolist(), im_.tolist()))


def run(vvp, L, nblk, gap, m1, k1, s1, rsblk=-1, m2=0, k2=1, s2=0, hold=(-1, -1), seed=0):
    rng = np.random.default_rng(seed)
    N = 1 << L
    blocks = [gen(rng, N) for _ in range(nblk)]
    with open(os.path.join(RTL, "tin.hex"), "w") as f:
        for bl in blocks:
            for a, b in bl:
                f.write("%016X\n" % (((a & 0xFFFFFFFF) << 32) | (b & 0xFFFFFFFF)))
    out = subprocess.check_output(["vvp", vvp, "+L=%d" % L, "+nblk=%d" % nblk, "+gap=%d" % gap,
                                   "+mode=%d" % m1, "+k=%d" % k1, "+stop=%d" % s1, "+rsblk=%d" % rsblk,
                                   "+mode2=%d" % m2, "+k2=%d" % k2, "+stop2=%d" % s2,
                                   "+hold0=%d" % hold[0], "+hold1=%d" % hold[1]], cwd=RTL, text=True)
    kv = dict(re.findall(r"(\w+)=(\S+)", out))
    # modello
    tr = T.Trace(N)
    tr.restart(m1, k1, bool(s1))
    exp = []
    for b, bl in enumerate(blocks):
        if b == rsblk + 1 and rsblk >= 0:
            tr.restart(m2, k2, bool(s2))
        exp.append(tr.block(bl))
    # confronto
    with open(os.path.join(RTL, "tout.txt")) as f:
        lines = f.read().split("\n")
    os.remove(os.path.join(RTL, "tout.txt")); os.remove(os.path.join(RTL, "tin.hex"))
    pos, dumps, good = 0, 0, True
    seqs = []
    while pos < len(lines) and lines[pos].strip():
        seq = int(lines[pos].split()[0])
        vals = [int(x) for x in lines[pos + 1:pos + 1 + N]]
        pos += 1 + N
        dumps += 1
        seqs.append(seq)
        if seq >= nblk or exp[seq] is None or vals != exp[seq]:
            good = False
            if seq < nblk and exp[seq] is not None:
                d = [i for i in range(N) if vals[i] != exp[seq][i]]
                print("   blocco %d: %d bin diversi, primo %d: %d atteso %d" % (seq, len(d), d[0], vals[d[0]], exp[seq][d[0]]))
            else:
                print("   blocco %d pubblicato ma il modello non lo pubblica" % seq)
            break
    last_pub = max([i for i, e in enumerate(exp) if e is not None], default=-1)
    good &= dumps > 0 and seqs[-1] == last_pub if dumps else False
    good &= int(kv["n"]) == tr.n and int(kv["done"]) == int(tr.done)
    nout = sum(1 for e in exp if e is not None)
    good &= int(kv["st_err"]) == 0 and int(kv["st_first"]) == nout
    return good, dumps, seqs, kv, tr


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-o", vvp, os.path.join(HW, "sim", "tb_fft_trace.v"),
                               os.path.join(RTL, "lsdr_fft_trace.v")])
        scen = [
            ("live, N=64, cicli consecutivi", dict(L=6, nblk=5, gap=0, m1=0, k1=1, s1=0)),
            ("max hold, N=128, spaziatura casuale", dict(L=7, nblk=8, gap=-1, m1=1, k1=1, s1=0)),
            ("min hold, N=64", dict(L=6, nblk=8, gap=1, m1=2, k1=1, s1=0)),
            ("media di potenza K=5, N=256", dict(L=8, nblk=12, gap=0, m1=3, k1=5, s1=0)),
            ("media logaritmica K=3, N=64", dict(L=6, nblk=12, gap=-1, m1=4, k1=3, s1=0)),
            ("media di potenza K=4 con stop", dict(L=6, nblk=10, gap=0, m1=3, k1=4, s1=1)),
            ("ripartenza max -> media log K=3 stop, HOLD", dict(L=6, nblk=12, gap=0, m1=1, k1=1, s1=0, rsblk=4,
                                                             m2=4, k2=3, s2=1, hold=(2, 4))),
            ("ripartenza media pot. -> min hold", dict(L=7, nblk=10, gap=-1, m1=3, k1=7, s1=0, rsblk=5,
                                                     m2=2, k2=1, s2=0)),
            ("media di potenza K=1000, N=64", dict(L=6, nblk=40, gap=0, m1=3, k1=1000, s1=0)),
            ("media logaritmica K=65535, N=64", dict(L=6, nblk=40, gap=0, m1=4, k1=65535, s1=0)),
            ("K=0 (vale 1), media di potenza", dict(L=6, nblk=4, gap=0, m1=3, k1=0, s1=0)),
            ("media di potenza K=2, N=8192", dict(L=13, nblk=3, gap=0, m1=3, k1=2, s1=0)),
        ]
        for i, (name, o) in enumerate(scen):
            good, dumps, seqs, kv, tr = run(vvp, seed=i + 1, **o)
            print("%-45s tracce %2d (ultima del blocco %2d) n=%s done=%s: %s" %
                  (name, dumps, seqs[-1] if seqs else -1, kv["n"], kv["done"], "OK" if good else "ERRORE"))
            ok &= good
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
