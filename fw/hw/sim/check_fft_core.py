#!/usr/bin/env python3
"""Verifica del nucleo FFT (lsdr_fft_core) da solo: tutte le N da 64 a 8192, blocchi consecutivi,
spaziature diverse (anche cicli consecutivi) e valori casuali tra i campioni validi; confronto bit a bit con tools/fft_model.py.
Uso (Windows): py check_fft_core.py"""
import os, sys, subprocess, tempfile, numpy as np
HW=os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),".."))
sys.path.insert(0, os.path.join(HW,"tools"))
import fft_model as M
RTL=os.path.join(HW,"rtl")
VVP=os.path.join(tempfile.gettempdir(),"lsdr_fft_core.vvp")
subprocess.check_call(["iverilog","-g2012","-o",VVP,os.path.join(HW,"sim","tb_fft_core.v"),os.path.join(RTL,"lsdr_fft_core.v")])
rng=np.random.default_rng(5)
ok=True
for L,gap in ((6,0),(6,1),(7,2),(8,0),(9,3),(10,0),(11,1),(12,0),(13,0),(13,1)):
    N=1<<L; F=3
    xi=rng.integers(-2**23,2**23,N*F); xq=rng.integers(-2**23,2**23,N*F)
    with open(os.path.join(RTL,"fin.hex"),"w") as f:
        for a,b in zip(xi,xq): f.write("%012X\n"%(((int(a)&0xFFFFFF)<<24)|(int(b)&0xFFFFFF)))
    subprocess.check_call(["vvp",VVP,"+L=%d"%L,"+gap=%d"%gap,"+n=%d"%(N*F)],cwd=RTL,stdout=subprocess.DEVNULL)
    d=np.loadtxt(os.path.join(RTL,"fout.txt"),dtype=np.int64,ndmin=2)
    d=d[N-1:]      # scarta il riempimento
    good=True
    for fr in range(F-1):   # frame complete in uscita
        seg=d[fr*N:(fr+1)*N]
        x=[(int(a),int(b)) for a,b in zip(xi[fr*N:(fr+1)*N],xq[fr*N:(fr+1)*N])]
        s=M.fft_stream(x,L)
        tags=seg[:,0]%N
        if not np.array_equal(tags,np.arange(N)): good=False; print("tag errati",tags[:8]); break
        if not (np.array_equal(seg[:,1],[a for a,b in s]) and np.array_equal(seg[:,2],[b for a,b in s])):
            good=False
            k=np.nonzero(seg[:,1]!=np.array([a for a,b in s]))[0]
            print("diff alla posizione",k[:5], seg[k[:3]], [s[i] for i in k[:3]]); break
    print("L=%2d gap=%d uscite %d: %s"%(L,gap,len(d)+N-1,"OK" if good else "ERRORE"))
    ok&=good
os.remove(os.path.join(RTL,"fin.hex")); os.remove(os.path.join(RTL,"fout.txt"))
print("ESITO:", "OK" if ok else "FALLITO")
sys.exit(0 if ok else 1)
