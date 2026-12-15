"""Programmatore della flash QSPI via Ethernet (firmware 0.19, comandi 0x50..0x54).

Scrive fw\\boot\\BOOT.BIN all'offset 0 della QSPI, cosi' la scheda parte da sola all'accensione. Il firmware 0.19 deve
essere in esecuzione (caricato via JTAG con run_bringup.tcl: funziona con qualsiasi modo di boot). Passi: legge ID e
capacita' della flash, controlla BOOT.BIN, cancella i blocchi da 64 KB che servono, scrive a pezzi da 1024 byte (il
firmware rilegge e confronta ogni pezzo), poi confronta il CRC-32 di tutta l'area scritta e rilegge tutto.

    py qspi_prog.py info
    py qspi_prog.py write [..\\..\\fw\\boot\\BOOT.BIN] [--yes] [--ip 192.168.50.2]
    py qspi_prog.py verify [file]
    py qspi_prog.py dump out.bin [--size 4194304]      copia della flash (backup / controllo)
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
import time
import zlib

from lsdr_net import LibreSDR, LsdrError

CMD_INFO, CMD_ERASE, CMD_READ, CMD_WRITE, CMD_CRC = 0x50, 0x51, 0x52, 0x53, 0x54
KEY_ERASE, KEY_WRITE = 0x45524153, 0x57524954
CHUNK = 1024
SECTOR = 0x10000
LIMIT = 0x1000000
DEFAULT_FILE = os.path.join("..", "..", "fw", "boot", "BOOT.BIN")
ERR = {-1: "inizializzazione QSPI", -2: "ID flash non valido", -3: "indirizzo fuori campo",
       -4: "timeout flash", -5: "verifica fallita (contenuto diverso dopo la scrittura)",
       -6: "indirizzo non allineato", -7: "errore di trasferimento SPI",
       -8: "flash protetta o non cancellata"}


def _call(sdr, cmd, addr=0, count=0, payload=b"", timeout=2.0, retries=3):
    try:
        return sdr.call(cmd, addr, count, payload, timeout=timeout, retries=retries)
    except LsdrError as e:
        code = getattr(e, "code", None)
        extra = ""
        if code is not None:
            extra = " - " + ERR.get(code, "codice %d" % code)
        raise SystemExit("ERRORE firmware: %s%s" % (e, extra))


def info(sdr):
    w = struct.unpack("<3I", _call(sdr, CMD_INFO))
    jid, cap, sr = w
    print("flash QSPI: ID JEDEC %06X (produttore %02X, tipo %02X, capacita' 2^%d), %d MB visibili, stato %02X"
          % (jid, jid >> 16, (jid >> 8) & 0xFF, jid & 0xFF, min(cap, LIMIT) >> 20, sr))
    return jid, cap


def load(path):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 0x100 or len(data) > LIMIT:
        raise SystemExit("%s: dimensione %d non plausibile" % (path, len(data)))
    if data[0x24:0x28] != b"XNLX":
        raise SystemExit("%s non sembra un BOOT.BIN Zynq (manca la firma XNLX a 0x24)" % path)
    return data


def read_flash(sdr, off, n, progress=True):
    out = bytearray()
    t0 = time.time()
    while len(out) < n:
        k = min(CHUNK, n - len(out))
        out += _call(sdr, CMD_READ, off + len(out), k)
        if progress and (len(out) // CHUNK) % 256 == 0:
            print("\r  lettura %6d / %d KB" % (len(out) >> 10, n >> 10), end="", flush=True)
    if progress:
        print("\r  lettura %6d / %d KB  (%.1f s)" % (n >> 10, n >> 10, time.time() - t0))
    return bytes(out)


def flash_crc(sdr, off, n):
    return struct.unpack("<I", _call(sdr, CMD_CRC, off, n, timeout=10.0, retries=1))[0]


def write(sdr, data, yes):
    jid, cap = info(sdr)
    n = len(data)
    nerase = (n + SECTOR - 1) // SECTOR * SECTOR
    if nerase > min(cap, LIMIT):
        raise SystemExit("il file (%d byte) non entra nella flash" % n)
    crc = zlib.crc32(data) & 0xFFFFFFFF
    print("BOOT.BIN: %d byte, CRC-32 %08X; cancello %d KB (%d blocchi da 64 KB) a partire da 0"
          % (n, crc, nerase >> 10, nerase // SECTOR))
    print("Il contenuto attuale della QSPI (Linux) va perso. Se si interrompe tra cancellazione e fine scrittura la")
    print("scheda non parte da sola finche' non si ripete l'operazione (JTAG e boot ROM restano funzionanti).")
    if not yes and input("Scrivo? [s/N] ").strip().lower() not in ("s", "si", "y", "yes"):
        raise SystemExit("annullato")
    t0 = time.time()
    for a in range(0, nerase, SECTOR):
        _call(sdr, CMD_ERASE, a, SECTOR, struct.pack("<I", KEY_ERASE), timeout=15.0, retries=1)
        print("\r  cancellazione %3d / %d" % (a // SECTOR + 1, nerase // SECTOR), end="", flush=True)
    print("  (%.1f s)" % (time.time() - t0))
    t0 = time.time()
    for a in range(0, n, CHUNK):
        part = data[a:a + CHUNK]
        _call(sdr, CMD_WRITE, a, len(part), struct.pack("<I", KEY_WRITE) + part, timeout=3.0, retries=3)
        if (a // CHUNK) % 64 == 0 or a + CHUNK >= n:
            print("\r  scrittura %6d / %d KB" % (min(a + CHUNK, n) >> 10, n >> 10), end="", flush=True)
    print("  (%.1f s)" % (time.time() - t0))
    verify(sdr, data)


def verify(sdr, data):
    n = len(data)
    crc = zlib.crc32(data) & 0xFFFFFFFF
    fc = flash_crc(sdr, 0, n)
    print("CRC-32 file %08X, flash %08X: %s" % (crc, fc, "UGUALI" if crc == fc else "DIVERSI"))
    if crc != fc:
        raise SystemExit("VERIFICA FALLITA (CRC)")
    back = read_flash(sdr, 0, n)
    if back != data:
        bad = next(i for i in range(n) if back[i] != data[i])
        raise SystemExit("VERIFICA FALLITA: primo byte diverso a %d" % bad)
    print("OK: la QSPI contiene BOOT.BIN (%d byte, rilettura completa identica)." % n)


def probe(sdr):
    """Diagnostica: scrive pattern noti in aree cancellate (offset 0x10000..) e mostra cosa c'e' davvero in flash."""
    info(sdr)
    for k, (off, n) in enumerate(((0x10000, 4), (0x10100, 16), (0x10200, 64), (0x10300, 256), (0x10400, 512), (0x10800, 1024))):
        pat = bytes((0x11 * (k + 1) + i) & 0xFF for i in range(n))
        try:
            sdr.call(CMD_WRITE, off, n, struct.pack("<I", KEY_WRITE) + pat, timeout=3.0, retries=1)
            res = "OK"
        except LsdrError as e:
            res = "ERR codice %s" % e.code
        got = _call(sdr, CMD_READ, off, min(n, 1024))
        bad = [i for i in range(n) if got[i] != pat[i]]
        print("scrittura %4d byte @%06X: %s; byte diversi %d" % (n, off, res, len(bad)))
        if bad:
            i = bad[0]
            print("   primo diverso a %d: atteso %s, letto %s" % (i, pat[i:i + 8].hex(" "), got[i:i + 8].hex(" ")))
            print("   inizio letto: %s" % got[:16].hex(" "))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["info", "write", "verify", "dump", "probe"])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--ip", default="192.168.50.2")
    ap.add_argument("--yes", action="store_true", help="non chiedere conferma")
    ap.add_argument("--size", type=int, default=4 << 20, help="byte da copiare con dump")
    a = ap.parse_args()
    sdr = LibreSDR(a.ip)
    try:
        if a.cmd == "info":
            info(sdr)
        elif a.cmd == "probe":
            probe(sdr)
        elif a.cmd == "write":
            write(sdr, load(a.file or DEFAULT_FILE), a.yes)
        elif a.cmd == "verify":
            info(sdr)
            verify(sdr, load(a.file or DEFAULT_FILE))
        else:
            if not a.file:
                raise SystemExit("serve il nome del file di uscita")
            info(sdr)
            with open(a.file, "wb") as f:
                f.write(read_flash(sdr, 0, a.size))
            print("scritto", a.file)
    finally:
        sdr.close()


if __name__ == "__main__":
    sys.exit(main())
