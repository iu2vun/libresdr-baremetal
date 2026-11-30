"""Prova del canale Ethernet della LibreSDR (firmware 0.11): eco UDP sulla porta 7.

Uso (Windows):  py eth_test.py [ip] [numero di pacchetti]
Default: 192.168.50.2, 2000 pacchetti di dimensione casuale 1..1472 byte.
Controlla che ogni risposta arrivi, sia identica e misura il tempo di andata e ritorno.
"""
import os
import random
import socket
import sys
import time


def main():
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.50.2"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.5)
    persi = errati = 0
    rtt = []
    tot = 0
    t0 = time.perf_counter()
    for i in range(n):
        size = 1472 if i % 10 == 0 else random.randint(1, 1472)
        data = i.to_bytes(4, "little") + os.urandom(max(0, size - 4))
        data = data[:size]
        t = time.perf_counter()
        s.sendto(data, (ip, 7))
        while True:
            try:
                r, src = s.recvfrom(2048)
            except socket.timeout:
                persi += 1
                break
            if src[0] != ip:
                continue
            if r != data:
                if len(r) >= 4 and len(data) >= 4 and r[:4] != data[:4]:
                    continue          # risposta in ritardo di un pacchetto precedente
                errati += 1
            else:
                rtt.append((time.perf_counter() - t) * 1e3)
                tot += 2 * size
            break
    dt = time.perf_counter() - t0
    print("pacchetti %d: ok %d, persi %d, errati %d" % (n, len(rtt), persi, errati))
    if rtt:
        rtt.sort()
        print("andata e ritorno: min %.3f ms, mediana %.3f ms, max %.3f ms" %
              (rtt[0], rtt[len(rtt) // 2], rtt[-1]))
        print("byte scambiati %d in %.2f s (%.2f MB/s, uno alla volta: misura di latenza, non di banda)" %
              (tot, dt, tot / dt / 1e6))
    print("ESITO:", "OK" if persi == 0 and errati == 0 else "FALLITO")


if __name__ == "__main__":
    main()
