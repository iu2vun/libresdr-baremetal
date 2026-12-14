"""Progetto del FIR a 127 prese del PL 0.5 (lsdr_dsp_fir_sym): sintesi, quantizzazione Q2.16, verifica con il
modello intero bit-exact, caricamento e lettura dalla scheda. Richiede numpy e scipy.

Catena nel PL: ingresso (x2048) -> CIC 5 stadi, R = rm1+1 -> FIR 127 prese -> semibanda /2 (escludibile).
Il FIR lavora alla frequenza fs_fir = fs_ingresso / R. Si caricano i 64 coefficienti distinti h[0..63]: h[k] vale
per le prese k e 126-k, h[63] e' la presa centrale (Q2.16: 65536 = 1,0; 18 bit con segno: -2,0 .. +1,99998).

    hu, info = design(30.72e6, 1, 4e6, 6e6, method="remez")        # coefficienti reali
    hq = quantize(hu)                                               # 64 interi, guadagno in continua 1,0 esatto
    print(report(hq, 30.72e6, 1, 4e6, 6e6))
    apply_to_board(sdr, hq)                                         # sdr = lsdr_net.Lsdr(...)

Da riga di comando:  py fir_design.py design --fs 30.72e6 --R 1 --fp 4e6 --fstop 6e6 --out fir.json
                     py fir_design.py show fir.json  |  apply fir.json  |  read"""
from __future__ import annotations

import argparse
import json
import sys
import time

import numpy as np

NU, NT = 64, 127
Q = 65536.0
CMIN, CMAX = -(1 << 17), (1 << 17) - 1            # 18 bit con segno
IN_PEAK = 2048 * 2048                              # ingresso a fondo scala dell'ADC (12 bit x2048) = 2^22
OUT_MAX = (1 << 23) - 1                            # uscita a 24 bit con segno

DSP_BASE = 0x2000
REG_CAPS, REG_CTRL, REG_APPLY, REG_STATUS = (DSP_BASE + 0x008, DSP_BASE + 0x00C, DSP_BASE + 0x010, DSP_BASE + 0x014)
COEF_BASE = DSP_BASE + 0x080

# semibanda del PL: 47 tap, Q2.16, h[2j] = _HB_EVEN[j] (j = 0..11), centro 32768, zeri sugli altri tap, simmetrico
_HB_EVEN = (-13, 38, -89, 179, -327, 557, -904, 1423, -2227, 3601, -6597, 20739)
METHODS = ("remez", "firls", "kaiser")


# ------------------------------------------------------------------ risposte in frequenza ------------------

def hb_taps() -> np.ndarray:
    q = np.zeros(47, dtype=np.int64)
    for j, v in enumerate(_HB_EVEN):
        q[2 * j] = v
        q[46 - 2 * j] = v
    q[23] = 32768
    return q


def fir_amp(hu, f, fs, scale: float = Q) -> np.ndarray:
    """Ampiezza (con segno, fase lineare tolta) del FIR simmetrico a 127 prese nelle frequenze f (Hz)."""
    h = np.asarray(hu, dtype=np.float64) / scale
    f = np.atleast_1d(np.asarray(f, dtype=np.float64))
    m = NU - 1 - np.arange(NU - 1)                                  # distanza dalla presa centrale
    w = 2.0 * np.pi * f[:, None] / fs
    return h[NU - 1] + 2.0 * (np.cos(w * m[None, :]) * h[None, :NU - 1]).sum(axis=1)


def hb_amp(f, fs_in) -> np.ndarray:
    q = hb_taps().astype(np.float64) / Q
    f = np.atleast_1d(np.asarray(f, dtype=np.float64))
    m = np.arange(1, 24)
    w = 2.0 * np.pi * f[:, None] / fs_in
    return q[23] + 2.0 * (np.cos(w * m[None, :]) * q[None, 23 - m]).sum(axis=1)


def cic_mag(f, fs_in, R: int, stages: int = 5) -> np.ndarray:
    """Modulo della risposta del CIC (ritardo differenziale 1), normalizzato a 1 in continua; f in Hz riferita
    alla frequenza di ingresso fs_in."""
    f = np.atleast_1d(np.asarray(f, dtype=np.float64))
    out = np.ones_like(f)
    if int(R) <= 1:
        return out
    x = np.pi * f / fs_in
    s = np.sin(x)
    nz = np.abs(s) > 1e-12
    out[nz] = np.abs(np.sin(R * x[nz]) / (R * s[nz])) ** stages
    return out


def db(a) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(np.abs(a), 1e-12))


# ------------------------------------------------------------------ progetto ------------------------------

def design(fs_in: float, R: int, fpass: float, fstop: float, method: str = "remez", att_db: float = 80.0,
           ripple_db: float = 0.1, droop: bool = True, nseg: int = 16) -> tuple[np.ndarray, dict]:
    """Coefficienti reali h[0..63] (guadagno in continua 1). fpass e fstop in Hz, riferite a fs_fir = fs_in/R.
    method: 'remez' (equiripple, passabanda piatta), 'firls' (minimi quadrati, con compensazione del CIC),
    'kaiser' (finestra, con compensazione del CIC). droop: compensa l'attenuazione del CIC in banda (solo firls e
    kaiser: con 'remez' viene ignorata). ripple_db e att_db fissano il peso relativo delle due bande."""
    from scipy import signal
    if method not in METHODS:
        raise ValueError("metodo sconosciuto %r (validi: %s)" % (method, ", ".join(METHODS)))
    R = int(R)
    fs = fs_in / R
    fn = fs / 2.0
    if not (0 < fpass < fstop <= fn):
        raise ValueError("servono 0 < fpass < fstop <= fs_fir/2 (fs_fir = %.6g Hz, meta' = %.6g Hz)" % (fs, fn))
    comp = bool(droop) and R > 1 and method != "remez"
    eff_taps = NT
    gfun = (lambda f: float(1.0 / max(cic_mag(f, fs_in, R)[0], 1e-3))) if comp else (lambda f: 1.0)
    dp = 10 ** (ripple_db / 20) - 1
    ds = 10 ** (-att_db / 20)
    wstop = max(1.0, dp / ds)
    edges = np.linspace(0.0, fpass, nseg + 1)
    if method == "remez":
        h, err = None, None
        for nt in (NT, 111, 95, 79, 63, 47, 31):                    # remez non converge se il filtro e' sovradimensionato:
            for wst in (wstop, wstop / 4, 1.0):                     # si riprova con meno prese (zeri ai due estremi)
                for gd in (64, 128, 24):
                    try:
                        h = signal.remez(nt, [0, fpass, fstop, fn], [1, 0], weight=[1, max(wst, 1.0)], fs=fs,
                                         maxiter=3000, grid_density=gd)
                        break
                    except ValueError as e:                          # noqa: PERF203
                        err = e
                if h is not None:
                    break
            if h is not None:
                if nt < NT:
                    pad = (NT - nt) // 2
                    h = np.concatenate([np.zeros(pad), h, np.zeros(pad)])
                    eff_taps = nt
                break
        if h is None:
            raise ValueError("Remez non converge (%s): provare firls o kaiser" % err)
    elif method == "firls":
        # minimi quadrati pesati su una griglia fitta (bersaglio in banda: 1/risposta del CIC; in banda oscura: 0)
        npb = max(200, int(3000 * fpass / (fpass + fn - fstop)))
        nsb = max(200, 3000 - npb)
        fg = np.concatenate([np.linspace(0.0, fpass, npb), np.linspace(fstop, fn, nsb)])
        dg = np.concatenate([[gfun(f) for f in fg[:npb]], np.zeros(nsb)])
        wg = np.concatenate([np.ones(npb), np.full(nsb, wstop)])
        m = NU - 1 - np.arange(NU - 1)
        phi = np.empty((len(fg), NU))
        phi[:, :NU - 1] = 2.0 * np.cos(2.0 * np.pi * fg[:, None] / fs * m[None, :])
        phi[:, NU - 1] = 1.0
        sw = np.sqrt(wg)
        hu0 = np.linalg.lstsq(phi * sw[:, None], dg * sw, rcond=None)[0]
        h = np.concatenate([hu0, hu0[-2::-1]])
    else:
        beta = float(signal.kaiser_beta(att_db))
        fc = 0.5 * (fpass + fstop)                                  # gradino a meta' transizione
        freq = list(edges) + [fc, fc, fn]
        gain = [gfun(e) for e in edges] + [gfun(fpass), 0.0, 0.0]
        h = signal.firwin2(NT, freq, gain, window=("kaiser", beta), fs=fs)
    hu = np.asarray(h[:NU], dtype=np.float64)
    hu = hu / (2.0 * hu[:-1].sum() + hu[-1])                       # guadagno in continua 1
    return hu, {"fs_in": fs_in, "R": R, "fs_fir": fs, "fpass": fpass, "fstop": fstop, "method": method,
                "att_db": att_db, "ripple_db": ripple_db, "droop": comp, "taps_effective": eff_taps}


def quantize(hu, gain_db: float = 0.0) -> np.ndarray:
    """64 coefficienti reali -> interi Q2.16. Il guadagno in continua e' portato esattamente a 65536*10^(g/20)
    correggendo la presa centrale (variazione dell'ordine di qualche unita' su 65536)."""
    h = np.asarray(hu, dtype=np.float64)
    if h.shape != (NU,):
        raise ValueError("servono %d coefficienti" % NU)
    g = 10 ** (gain_db / 20)
    h = h / (2.0 * h[:-1].sum() + h[-1]) * g
    q = np.rint(h * Q).astype(np.int64)
    target = int(round(Q * g))
    q[-1] += target - int(2 * q[:-1].sum() + q[-1])
    if q.min() < CMIN or q.max() > CMAX:
        raise ValueError("coefficienti fuori dal campo Q2.16 (da -2,0 a +1,99998): ridurre il guadagno")
    return q


def full_taps(hu) -> np.ndarray:
    hu = np.asarray(hu, dtype=np.int64)
    return np.concatenate([hu, hu[-2::-1]])


# ------------------------------------------------------------------ modello intero del PL ------------------

def fir_model(x, hu) -> tuple[np.ndarray, bool]:
    """Come lsdr_dsp_fir_sym: y = sat24((sum h[k] x[n-k] + 2^15) >> 16), linea inizialmente a zero.
    Restituisce (y, saturato)."""
    h = full_taps(hu)
    acc = np.convolve(np.asarray(x, dtype=np.int64), h)[:len(x)]
    y = (acc + (1 << 15)) >> 16
    sat = (y > OUT_MAX) | (y < -(1 << 23))
    return np.clip(y, -(1 << 23), OUT_MAX), bool(sat.any())


def tone_gain_db(hq, f: float, fs: float, n: int = 6000, amp: float = IN_PEAK / 4) -> float:
    """Guadagno misurato con il modello intero su un tono reale a frequenza f (Hz)."""
    k = np.arange(n)
    x = np.rint(amp * np.cos(2 * np.pi * f * k / fs + 0.4)).astype(np.int64)
    y, _ = fir_model(x, hq)
    t = k[NT * 2:]
    w = np.exp(-2j * np.pi * f * t / fs)
    ax = abs(2 * np.mean(x[NT * 2:] * w))
    ay = abs(2 * np.mean(y[NT * 2:] * w))
    return float(20 * np.log10(ay / ax))


# ------------------------------------------------------------------ analisi -------------------------------

def analyze(hq, fs_in: float, R: int, fpass: float, fstop: float, hb: bool = True) -> dict:
    hq = np.asarray(hq, dtype=np.int64)
    R = int(R)
    fs = fs_in / R
    fn = fs / 2.0
    fp = np.linspace(0.0, fpass, 400)
    fst = np.linspace(fstop, fn, 3000)
    a_p, a_s = fir_amp(hq, fp, fs), fir_amp(hq, fst, fs)
    dc = float((2 * hq[:-1].sum() + hq[-1]) / Q)
    chain = np.abs(a_p) * cic_mag(fp, fs_in, R)
    if hb:
        chain = chain * np.abs(hb_amp(fp, fs))
    l1 = float((2 * np.abs(hq[:-1]).sum() + abs(hq[-1])) / Q)
    fall = np.linspace(0, fn, 4000)
    peak = float(np.abs(fir_amp(hq, fall, fs)).max())
    return {
        "dc_gain": dc, "dc_gain_db": float(db(dc)),
        "fir_pass_ripple_db": float(db(np.abs(a_p).max()) - db(np.abs(a_p).min())),
        "chain_pass_ripple_db": float(db(chain.max()) - db(chain.min())),
        "chain_pass_edge_db": float(db(chain[-1]) - db(chain[0])),
        "fir_stop_att_db": float(db(dc) - db(np.abs(a_s).max())),
        "peak_gain_db": float(db(peak)),
        "l1_gain": l1, "worst_case_out": IN_PEAK * l1,
        "saturation_possible": bool(IN_PEAK * l1 > OUT_MAX),
        "hb_in_band": bool(fpass <= 0.2 * fs) if hb else None,
        "fs_fir": fs,
    }


def report(hq, fs_in: float, R: int, fpass: float, fstop: float, hb: bool = True) -> str:
    a = analyze(hq, fs_in, R, fpass, fstop, hb)
    fs = a["fs_fir"]
    L = ["FIR 127 prese: fs ingresso %.6g MS/s, R = %d, fs_fir = %.6g MS/s, semibanda %s" %
         (fs_in / 1e6, R, fs / 1e6, "attivo" if hb else "escluso"),
         "  guadagno in continua %.6f (%.4f dB)" % (a["dc_gain"], a["dc_gain_db"]),
         "  banda passante 0..%.4g MHz: ondulazione FIR %.4f dB, catena (CIC%s) %.4f dB, scarto al bordo %.4f dB" %
         (fpass / 1e6, a["fir_pass_ripple_db"], "+FIR+semibanda" if hb else "+FIR", a["chain_pass_ripple_db"],
          a["chain_pass_edge_db"]),
         "  banda oscura %.4g..%.4g MHz: attenuazione minima del FIR %.1f dB" % (fstop / 1e6, fs / 2e6,
                                                                               a["fir_stop_att_db"]),
         "  guadagno massimo %.3f dB; somma dei |h| = %.3f (uscita massima con ingresso a fondo scala ADC: %d, "
         "limite %d)" % (a["peak_gain_db"], a["l1_gain"], int(a["worst_case_out"]), OUT_MAX),
         "  saturazione: %s" % ("POSSIBILE solo con ingresso a fondo scala e segni sfavorevoli (somma |h| > 2)"
                                if a["saturation_possible"] else "impossibile con ingresso entro il fondo scala ADC")]
    if hb and not a["hb_in_band"]:
        L.append("  ATTENZIONE: la banda passante supera 0,2 fs_fir, il limite utile del semibanda (0,2 fs ingresso "
                 "semibanda, arresto da 0,3)")
    L.append("  frequenza [MHz]   FIR [dB]   CIC [dB]   semibanda [dB]   totale [dB]")
    for f in np.linspace(0, fs / 2, 13):
        fa = float(db(fir_amp(hq, [f], fs)[0]))
        ca = float(db(cic_mag([f], fs_in, R)[0]))
        ha = float(db(hb_amp([f], fs)[0])) if hb else 0.0
        L.append("  %14.4f  %9.2f  %9.2f  %14.2f  %12.2f" % (f / 1e6, fa, ca, ha, fa + ca + ha))
    return "\n".join(L)


# ------------------------------------------------------------------ file e scheda -------------------------

def save_json(path: str, hq, meta: dict | None = None):
    d = {"tipo": "lsdr_fir", "versione": 1, "prese": NT, "formato": "Q2.16", "coef": [int(v) for v in hq]}
    if meta:
        d["meta"] = {k: (float(v) if isinstance(v, (np.floating, float)) else v) for k, v in meta.items()}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)


def load_json(path: str) -> tuple[np.ndarray, dict]:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if d.get("tipo") != "lsdr_fir" or len(d.get("coef", [])) != NU:
        raise ValueError("%s non e' un file FIR valido (servono %d coefficienti)" % (path, NU))
    q = np.asarray(d["coef"], dtype=np.int64)
    if q.min() < CMIN or q.max() > CMAX:
        raise ValueError("coefficienti fuori campo Q2.16")
    return q, d.get("meta", {})


def _sx18(v: int) -> int:
    v &= 0x3FFFF
    return v - (1 << 18) if v & 0x20000 else v


def load_from_board(sdr) -> np.ndarray:
    return np.array([_sx18(w) for w in sdr.rd_block(COEF_BASE, NU)], dtype=np.int64)


def apply_to_board(sdr, hq, apply: bool = True, timeout: float = 2.0) -> dict:
    """Scrive i 64 coefficienti, li rilegge per verifica e, con apply=True, dà APPLY (la catena viene azzerata e
    riparte, quindi il flusso si interrompe per un istante). Restituisce lo STATUS dopo l'APPLY."""
    hq = np.asarray(hq, dtype=np.int64)
    if hq.shape != (NU,) or hq.min() < CMIN or hq.max() > CMAX:
        raise ValueError("coefficienti non validi")
    sdr.wr_block(COEF_BASE, [int(v) & 0x3FFFF for v in hq])
    back = load_from_board(sdr)
    bad = np.nonzero(back != hq)[0]
    if len(bad):
        raise IOError("verifica fallita sui coefficienti %s (scritto %s, letto %s)" %
                      (bad[:6].tolist(), hq[bad[:6]].tolist(), back[bad[:6]].tolist()))
    st = {"verificato": True}
    if apply:
        sdr.wr(REG_APPLY, 1)
        t0 = time.time()
        while True:
            s = sdr.rd(REG_STATUS)
            if not (s & 2):
                break
            if time.time() - t0 > timeout:
                raise TimeoutError("APPLY non terminato entro %.1f s (STATUS 0x%x)" % (timeout, s))
            time.sleep(0.01)
        st.update({"status": s, "in_funzione": bool(s & 1), "sat_cic": bool(s & 4), "sat_fir": bool(s & 8),
                   "sat_semibanda": bool(s & 16)})
    return st


# ------------------------------------------------------------------ riga di comando ----------------------

def _main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sp = p.add_subparsers(dest="cmd", required=True)
    d = sp.add_parser("design", help="progetta, quantizza e mostra il rapporto")
    d.add_argument("--fs", type=float, default=30.72e6, help="frequenza di campionamento all'ingresso del CIC (Hz)")
    d.add_argument("--R", type=int, default=1, help="decimazione del CIC")
    d.add_argument("--fp", type=float, required=True, help="fine banda passante (Hz)")
    d.add_argument("--fstop", type=float, required=True, help="inizio banda oscura (Hz)")
    d.add_argument("--method", choices=METHODS, default="remez")
    d.add_argument("--att", type=float, default=80.0, help="attenuazione di progetto (dB)")
    d.add_argument("--ripple", type=float, default=0.1, help="ondulazione in banda di progetto (dB)")
    d.add_argument("--no-droop", action="store_true", help="non compensare il CIC")
    d.add_argument("--gain", type=float, default=0.0, help="guadagno in continua (dB)")
    d.add_argument("--no-hb", action="store_true", help="semibanda escluso")
    d.add_argument("--out", help="salva i coefficienti in un file JSON")
    s = sp.add_parser("show", help="rapporto di un file JSON")
    s.add_argument("file")
    s.add_argument("--fs", type=float, default=30.72e6)
    s.add_argument("--R", type=int, default=1)
    s.add_argument("--fp", type=float, required=True)
    s.add_argument("--fstop", type=float, required=True)
    s.add_argument("--no-hb", action="store_true")
    a = sp.add_parser("apply", help="carica un file JSON sulla scheda")
    a.add_argument("file")
    a.add_argument("--ip", default="192.168.50.2")
    a.add_argument("--no-apply", action="store_true", help="scrive e verifica ma non da' APPLY")
    r = sp.add_parser("read", help="legge i coefficienti dalla scheda")
    r.add_argument("--ip", default="192.168.50.2")
    r.add_argument("--out")
    args = p.parse_args(argv)

    if args.cmd == "design":
        hu, info = design(args.fs, args.R, args.fp, args.fstop, args.method, args.att, args.ripple, not args.no_droop)
        if args.R > 1 and not args.no_droop and not info["droop"]:
            print("nota: il metodo %s non compensa il CIC (usare firls o kaiser)" % args.method)
        hq = quantize(hu, args.gain)
        print(report(hq, args.fs, args.R, args.fp, args.fstop, not args.no_hb))
        if args.out:
            save_json(args.out, hq, info)
            print("salvato in", args.out)
    elif args.cmd == "show":
        hq, _ = load_json(args.file)
        print(report(hq, args.fs, args.R, args.fp, args.fstop, not args.no_hb))
    else:
        import lsdr_net
        sdr = lsdr_net.LibreSDR(args.ip)
        if args.cmd == "apply":
            hq, _ = load_json(args.file)
            print(apply_to_board(sdr, hq, apply=not args.no_apply))
        else:
            hq = load_from_board(sdr)
            print("coefficienti letti:", hq.tolist())
            if args.out:
                save_json(args.out, hq)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
