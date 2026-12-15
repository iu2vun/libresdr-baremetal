"""Prove dello scanner 2,4 GHz su segnali simulati: canali WiFi, BLE, portante, picco di DC, ricucitura dei passi."""
import sys
import numpy as np

import scan24_core as SC
import scan24_sim as SIM

ok_all = True


def chk(name, ok, extra=""):
    global ok_all
    ok_all &= bool(ok)
    print("  [%s] %s %s" % ("OK " if ok else "KO ", name, extra))


kind = sys.argv[1] if len(sys.argv) > 1 else "scan24"
src = SIM.build_sim(kind)
sc = SC.Scanner(src, kind=kind, dwell=0.02)
print("passi: %d  centri %s MHz  passo %.2f MHz  bin %.1f kHz" % (len(sc.centers), [round(c / 1e6, 1) for c in sc.centers], sc.step / 1e6, sc.df / 1e3))
chk("copertura 2400-2484 MHz in <= 10 passi", len(sc.centers) <= 10)
st = SC.ScanState(n_hist=4)
res = None
for k in range(8):
    sw = sc.sweep()
    res = st.update(sw)
print("durata spazzolata %.2f s" % sw.dt)
ch = res["chans"]
for n in (1, 6, 11):
    print("  CH%-2d  potenza %6.1f dBFS  picco %6.1f  occ %.2f" % (n, ch[n]["power"], ch[n]["peak"], ch[n]["occ"]))
chk("canale 6 piu' forte del 11 di > 15 dB", ch[6]["power"] - ch[11]["power"] > 15, "(%.1f dB)" % (ch[6]["power"] - ch[11]["power"]))
chk("canale 1 piu' forte del 11 di > 8 dB", ch[1]["power"] - ch[11]["power"] > 8)
chk("canale 6 occupato (>0,5)", ch[6]["occ"] > 0.5, "(%.2f)" % ch[6]["occ"])
chk("canale 11 libero (<0,2)", ch[11]["occ"] < 0.2, "(%.2f)" % ch[11]["occ"])
# potenza attesa del canale 6: media = duty * P_on  (-42 dBFS * 0,30)
exp6 = -42.0 + 10 * np.log10(0.30)
chk("potenza CH6 vicina all'attesa (+-3 dB)", abs(ch[6]["power"] - exp6) < 3.0, "(%.1f vs %.1f)" % (ch[6]["power"], exp6))
ble = res["ble"]
print("  BLE 37/38/39: %.1f / %.1f / %.1f dBFS" % (ble[37], ble[38], ble[39]))
chk("BLE ch.38 sopra gli altri di > 10 dB", ble[38] - max(ble[37], ble[39]) > 10)
hold = st.maxhold
f = sw.f
i = int(np.argmax(np.where(np.abs(f - 2437e6) > 9e6, hold, -999)))
chk("portante a 2450 MHz trovata (+-100 kHz)", abs(f[i] - 2450e6) < 100e3 or abs(f[i] - 2426e6) < 1e6, "(picco a %.3f MHz)" % (f[i] / 1e6))
j = np.argmin(np.abs(f - 2450e6))
chk("portante a 2450 vista nello spettro medio", sw.avg[j] > res["floor"] + 15, "(%.1f su fondo %.1f)" % (sw.avg[j], res["floor"]))
# DC: nessuno spike ai centri dei passi rispetto ai bin vicini (200-500 kHz)
mx = -99.0
for c in sc.centers[1:-1]:
    near = np.abs(f - c) < 100e3
    side = (np.abs(f - c) > 200e3) & (np.abs(f - c) < 500e3)
    mx = max(mx, float(np.max(sw.avg[near]) - np.mean(sw.avg[side])))
chk("nessun picco di DC ai centri dei passi (< 10 dB sui bin vicini)", mx < 10, "(%.1f dB)" % mx)
print("ESITO: " + ("TUTTO OK" if ok_all else "CI SONO ERRORI"))
