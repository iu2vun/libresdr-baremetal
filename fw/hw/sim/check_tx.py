#!/usr/bin/env python3
"""Verifica del blocco TX (lsdr_tx + lsdr_duc) contro il modello tools/duc_model.py, bit a bit:
registri, sorgenti (costante, rumore), FIR, semibanda x2, CIC a interpolazione, NCO e mixer, 12 bit,
saturazioni e assenza di svuotamenti al ritmo massimo (una richiesta ogni 2 cicli di l_clk).
Uso (Windows): py check_tx.py     (serve Icarus Verilog nel PATH)"""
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
sys.path.insert(0, os.path.join(HW, "tools"))
import duc_model as M  # noqa: E402

COMP = [445, -1298, 764, 1578, -986, -4352, -5989, 85223, -5989, -4352, -986, 1578, 764, -1298, 445]
PASS = [65536] + [0] * 14


def run(vvp, name, n, coef, R, hb, inc=0, poff=0, src="noise", const=0, nsh=4, gap=2, g=0, expect_ovf=None):
    rm1, sh, C = M.cic_cfg(R, g)
    with open(os.path.join(RTL, "txcoef.hex"), "w") as f:
        for c in coef:
            f.write("%05X\n" % (c & 0x3FFFF))
    args = dict(src=0 if src == "const" else 1, nsh=nsh, hb=int(hb), rm1=rm1, sh=sh, c=C, n=n, gap=gap)
    out = subprocess.check_output(["vvp", vvp] + ["+%s=%d" % kv for kv in args.items()] +
                                  ["+const=%x" % const, "+inc=%x" % inc, "+poff=%x" % poff], cwd=RTL, text=True)
    kv = dict(re.findall(r"(\w+)=(\S+)", out))
    got = np.loadtxt(os.path.join(RTL, "txout.txt"), dtype=np.int64, ndmin=2)
    for fn in ("txcoef.hex", "txout.txt"):
        os.remove(os.path.join(RTL, fn))
    ei, eq, fl = M.duc(n, coef, R, hb, inc, poff, src, const, nsh, g)
    errs = []
    if got.shape[0] != n:
        errs.append("campioni %d invece di %d" % (got.shape[0], n))
    else:
        bad = np.nonzero((got[:, 0] != np.array(ei[:n])) | (got[:, 1] != np.array(eq[:n])))[0]
        if len(bad):
            k = bad[0]
            errs.append("campione %d = (%d, %d) atteso (%d, %d)" % (k, got[k, 0], got[k, 1], ei[k], eq[k]))
    if int(kv["ur_after"]):
        errs.append("%s svuotamenti dopo l'avvio" % kv["ur_after"])
    st = int(kv["status"], 16)
    hw = {"fir": bool(st & 4), "hb": bool(st & 8), "cic": bool(st & 16), "mix": bool(st & 32)}
    if not st & 1:
        errs.append("catena non in funzione")
    if hw != fl:
        errs.append("saturazioni PL %s, modello %s" % (hw, fl))
    if expect_ovf is not None and any(fl.values()) != expect_ovf:
        errs.append("scenario: saturazione attesa %s" % expect_ovf)
    rms = float(np.sqrt(np.mean(np.array(ei[:n], float) ** 2 + np.array(eq[:n], float) ** 2)))
    print("%-52s %5d campioni, RMS %7.1f LSB, svuotamenti iniziali %3s: %s" %
          (name, got.shape[0], rms, kv["underruns"], "OK" if not errs else "ERRORE: " + "; ".join(errs)))
    return not errs, kv


def main():
    if shutil.which("iverilog") is None:
        sys.exit("iverilog/vvp non trovati nel PATH")
    ok = True
    with tempfile.TemporaryDirectory() as work:
        vvp = os.path.join(work, "t.vvp")
        subprocess.check_call(["iverilog", "-g2012", "-I", RTL, "-o", vvp, os.path.join(SIM, "tb_tx.v"),
                               os.path.join(RTL, "lsdr_tx.v"), os.path.join(RTL, "lsdr_duc.v"),
                               os.path.join(RTL, "lsdr_dsp_fir.v"), os.path.join(RTL, "lsdr_dsp_cic.v"),
                               os.path.join(RTL, "lsdr_dsp_nco.v")])
        rng = np.random.default_rng(7)
        rnd = [int(v) for v in rng.integers(-30000, 30000, 15)]
        rnd[7] = 65536
        scen = [
            ("rumore, comp. CIC, semibanda, R=4, NCO",
             dict(n=1500, coef=COMP, R=4, hb=True, inc=0x0A3D70A4, poff=0x1234, nsh=5)),
            ("rumore, passante, senza semibanda, R=1 (ritmo massimo)",
             dict(n=1200, coef=PASS, R=1, hb=False, inc=0x12345678, nsh=4)),
            ("rumore, semibanda, R=1 (ritmo massimo)",
             dict(n=1200, coef=PASS, R=1, hb=True, inc=0xF0000000, nsh=4)),
            ("rumore, coefficienti casuali, R=37",
             dict(n=1200, coef=rnd, R=37, hb=True, inc=0x05555555, nsh=6)),
            ("costante -> portante a f_NCO, R=16",
             dict(n=2400, coef=COMP, R=16, hb=True, inc=0x02000000, src="const", const=0x30001000)),
            ("costante, R=300, richieste ogni 5 cicli",
             dict(n=700, coef=PASS, R=300, hb=False, inc=0, src="const", const=0x7FFF8001, gap=5)),
            ("saturazione (FIR x2 su rumore pieno)",
             dict(n=500, coef=[131071] + [0] * 14, R=2, hb=True, inc=0x10000000, nsh=0, expect_ovf=True)),
            ("guadagno CIC g=1 (saturazione nella scala)",
             dict(n=500, coef=PASS, R=8, hb=False, inc=0, nsh=0, g=1, expect_ovf=True)),
        ]
        kv = {}
        for name, o in scen:
            good, kv = run(vvp, name, **o)
            ok &= good
        print("ID %s VERSION %s CAPS %s, coefficiente 1 riletto %s" % (kv["id"], kv["ver"], kv["caps"], kv["coef1"]))
        ok &= kv["id"] == "54584430" and kv["ver"] == "00000001"
    print("ESITO:", "OK" if ok else "FALLITO")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
