"""Prove di rf433_core: telecomando EV1527 (PWM), PPM, Manchester, con rumore, dagli impulsi e da IQ."""
import sys

import numpy as np

import rf433_core as R

ok = True
rng = np.random.default_rng(5)


def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("  [%s] %s %s" % ("OK " if cond else "KO ", name, extra))


print("1) EV1527 dagli impulsi ideali (T = 350 us, 4 ripetizioni)")
pk, rep = R.analyze_pulses(R.gen_ev1527(0xA5C3E, 0b1010))
chk("4 pacchetti di dati", len(pk) == 4, "(%d)" % len(pk))
chk("PWM, T = 350 us", pk[0].mod == "PWM" and abs(pk[0].T_us - 350) < 10, "(%s %.0f)" % (pk[0].mod, pk[0].T_us))
chk("24 bit, protocollo EV1527", len(pk[0].bits) == 24 and pk[0].proto == "EV1527/PT2262", pk[0].proto)
chk("indirizzo A5C3E, dati 1010", pk[0].fields.get("indirizzo") == "A5C3E" and pk[0].fields.get("tasti") == "1010", str(pk[0].fields))
chk("4 ripetizioni identiche", list(rep.values()) == [4], str(rep))

print("2) EV1527 da IQ a 250 kS/s con rumore (SNR 15 dB)")
x = R.pulses_to_iq(R.gen_ev1527(0x12345, 0b0110), 250e3, amp=0.3, noise_db=15, rng=rng)
(pk, rep), pul = R.analyze_iq(x, 250e3)
good = [p for p in pk if p.fields.get("indirizzo") == "12345" and p.fields.get("tasti") == "0110"]
chk("almeno 3 pacchetti su 4 decodificati", len(good) >= 3, "(%d su %d)" % (len(good), len(pk)))

print("3) PPM a 1 bit/impulso (distanza 500/1500 us)")
bits = "1011001110100101"
pk, rep = R.analyze_pulses(R.gen_ppm(bits))
chk("PPM, bit corretti", pk and pk[0].mod == "PPM" and pk[0].bits == bits, "(%s %s)" % (pk[0].mod if pk else None, pk[0].bits if pk else None))
chk("hex %s" % ("%04X" % int(bits, 2)), pk[0].hex == "%04X" % int(bits, 2))

print("4) Manchester a 1 kbit/s (T = 500 us)")
bits = "110100101110001011010010"
pk, rep = R.analyze_pulses(R.gen_manchester(bits))
chk("Manchester, tempo base 500 us", pk and pk[0].mod == "MANCHESTER" and abs(pk[0].T_us - 500) < 20, "(%s %.0f)" % (pk[0].mod, pk[0].T_us))
chk("bit dopo il preambolo", pk and pk[0].bits.endswith(bits), pk[0].bits if pk else "")
x = R.pulses_to_iq(R.gen_manchester(bits), 250e3, amp=0.4, noise_db=18, rng=rng)
(pk, rep), pul = R.analyze_iq(x, 250e3)
chk("da IQ con rumore: bit corretti in almeno 2 ripetizioni su 3", sum(1 for p in pk if p.bits.endswith(bits)) >= 2, "(%d)" % sum(1 for p in pk if p.bits.endswith(bits)))
print("5) solo rumore")
x = R.pulses_to_iq([], 250e3, amp=0.0, noise_db=0, rng=rng)
x = 0.05 * (rng.standard_normal(250000) + 1j * rng.standard_normal(250000))
(pk, rep), pul = R.analyze_iq(x, 250e3)
chk("nessun pacchetto riconosciuto", not any(p.bits for p in pk), "(%d pacchetti)" % len(pk))
print("ESITO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
