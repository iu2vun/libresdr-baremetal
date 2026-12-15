"""Prove di adsb_core: CRC24, messaggi noti (identificazione, posizione CPR, velocita'), correzione di un bit,
demodulazione di un flusso sintetico a varie fs con rumore e frequenza sbagliata, tracker."""
import sys

import numpy as np

import adsb_core as A

ok = True
rng = np.random.default_rng(11)


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


IDENT = int("8D4840D6202CC371C32CE0576098", 16)
POS_E = int("8D40621D58C382D690C8AC2863A7", 16)
POS_O = int("8D40621D58C386435CC412692AD6", 16)
VEL = int("8D485020994409940838175B284F", 16)

print("1) CRC e messaggi noti")
for nm, v in (("ident", IDENT), ("posizione pari", POS_E), ("posizione dispari", POS_O), ("velocita'", VEL)):
    chk("CRC24 = 0 su %s" % nm, A.crc24(v, 112) == 0)
d = A.decode_frame(IDENT)
chk("ident: ICAO 4840D6, nominativo KLM1023", d["icao"] == "4840D6" and d["callsign"] == "KLM1023", "(%s)" % d.get("callsign"))
e, o = A.decode_frame(POS_E), A.decode_frame(POS_O)
chk("posizione: quota 38000 ft", e["alt_ft"] == 38000 and not e["odd"] and o["odd"], "(%s)" % e.get("alt_ft"))
lat, lon = A.cpr_global(e["lat_cpr"], e["lon_cpr"], o["lat_cpr"], o["lon_cpr"], last_even=True)
chk("CPR globale, pari piu' recente = 52,2572 N 3,9194 E", abs(lat - 52.2572) < 1e-3 and abs(lon - 3.91937) < 1e-3, "(%.5f %.5f)" % (lat, lon))
lat, lon = A.cpr_global(e["lat_cpr"], e["lon_cpr"], o["lat_cpr"], o["lon_cpr"], last_even=False)
chk("CPR globale, dispari piu' recente = 52,2658 N 3,9389 E", abs(lat - 52.26578) < 1e-3 and abs(lon - 3.93891) < 1e-3, "(%.5f %.5f)" % (lat, lon))
lat2, lon2 = A.cpr_local(e["lat_cpr"], e["lon_cpr"], False, 52.258, 3.918)
chk("CPR locale dallo stesso punto", abs(lat2 - 52.2572) < 0.01 and abs(lon2 - 3.919) < 0.01, "(%.5f %.5f)" % (lat2, lon2))
v = A.decode_frame(VEL)
chk("velocita' 159 kt, rotta 182,9, -832 ft/min", abs(v["speed_kt"] - 159.2) < 0.5 and abs(v["heading"] - 182.88) < 0.2 and v["vrate_fpm"] == -832,
    "(%.1f kt, %.2f, %s)" % (v["speed_kt"], v["heading"], v["vrate_fpm"]))
m = A.make_ident(0xABCDEF, "TOR1234", 3)
d = A.decode_frame(m)
chk("ident generata e riletta", A.crc24(m, 112) == 0 and d["callsign"] == "TOR1234" and d["icao"] == "ABCDEF", "(%s)" % d["callsign"])
bad = IDENT ^ (1 << 40)
v2, fb = A.fix_single_bit(bad)
chk("correzione di 1 bit", v2 == IDENT and fb == 40)
chk("2 bit sbagliati non corretti", A.fix_single_bit(IDENT ^ (1 << 40) ^ (1 << 77))[0] in (None,) or A.fix_single_bit(IDENT ^ (1 << 40) ^ (1 << 77))[0] != IDENT)
chk("NL(0)=59, NL(52,26)=36, NL(87)=2", A.nl(0) == 59 and A.nl(52.2572) == 36 and A.nl(87) == 2, "(%d)" % A.nl(52.2572))

print("2) demodulazione di un flusso sintetico")
frames = [(IDENT, 112), (POS_E, 112), (POS_O, 112), (VEL, 112), (m, 112)]
for fs in (2e6, 2.4e6, 3.84e6, 8e6):
    for snr in ((25, 22) if fs <= 2e6 else (25, 14)):
        x = A.modulate(frames, fs, amp=[1, 0.8, 0.9, 0.5, 1.0], rng=rng, noise_db=snr, cfo_hz=40e3)
        x = np.concatenate([np.zeros(500, np.complex64), x, np.zeros(500, np.complex64)])
        fr = A.find_frames(x, fs, remove_dc=False)
        got = [f.value for f in fr]
        chk("fs %.2f MS/s, SNR %d dB: %d/5 messaggi" % (fs / 1e6, snr, len(set(got) & {f for f, _ in frames})),
            len(set(got) & {f for f, _ in frames}) >= (5 if snr >= 25 else 4))
print("2b) continua del ricevitore (offset complesso 0,4) con traffico rado")
ff = [(IDENT, 112), (POS_E, 112)]
x = A.modulate(ff, 2.4e6, rng=rng, noise_db=25, spacing_us=3000, lead_us=2000)
x = x + 0.4 * (1 + 1j)
fr = A.find_frames(x, 2.4e6)
chk("2/2 messaggi con la continua tolta dalla mediana", len({f.value for f in fr}) == 2, "(%d)" % len(fr))
fr = A.find_frames(x, 2.4e6, remove_dc=False)
chk("(senza correzione la continua li nasconde)", len(fr) < 2, "(%d)" % len(fr))
print("3) falsi allarmi sul solo rumore")
x = (rng.standard_normal(2_000_000) + 1j * rng.standard_normal(2_000_000)).astype(np.complex64)
chk("nessun messaggio in 1 s di rumore", len(A.find_frames(x, 2e6)) == 0)
print("4) sovrapposizione: ampiezze molto diverse e messaggi ravvicinati")
x = A.modulate(frames * 3, 2.4e6, amp=[1, 0.05] * 7 + [1], spacing_us=30, rng=rng, noise_db=30)
fr = A.find_frames(x, 2.4e6, remove_dc=False)
chk("i messaggi forti vengono trovati", sum(1 for f in fr if f.value in (IDENT, VEL, POS_O, m)) >= 4, "(%d trovati)" % len(fr))

print("5) tracker")
tr = A.Tracker()
x = A.modulate([(IDENT, 112), (POS_E, 112), (POS_O, 112), (VEL, 112)], 2e6, rng=rng, noise_db=30)
t = 100.0
for f in A.find_frames(x, 2e6, remove_dc=False):
    tr.update(f, t)
    t += 0.1
a, b, c = tr.ac.get("4840D6"), tr.ac.get("40621D"), tr.ac.get("485020")
chk("4840D6: nominativo KLM1023", a is not None and a.callsign == "KLM1023")
chk("40621D: quota 38000 ft e posizione globale 52,26 N 3,92 E", b is not None and b.alt_ft == 38000 and abs(b.lat - 52.26) < 0.02 and abs(b.lon - 3.93) < 0.02,
    "(%s %s %s)" % (b and b.alt_ft, b and b.lat, b and b.lon))
chk("485020: 159 kt, rotta 183, -832 ft/min", c is not None and abs(c.speed_kt - 159.2) < 0.5 and c.vrate_fpm == -832)
tr.purge(1000.0)
chk("scadenza dopo 60 s", not tr.ac)
print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
