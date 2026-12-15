"""TX da DDR (passi 5b e 5c): forme d'onda o flussi dal PC verso il DAC attraverso la DUC.

Il PC manda i campioni I/Q (16+16 bit con segno) su UDP 50002 al firmware 0.18, che li scrive nel buffer TX in DDR
(0x2C000000, 256 MB); il PL (lsdr_txdma) li legge e li passa alla DUC come sorgente 2 ("ddr"). I campioni sono alla
frequenza d'ingresso della DUC: fs_in = 30,72 MHz / R / (2 con la semibanda). Uso da riga di comando:

    py tx_ddr.py tone 433.92 [--khz 100] [--R 16] [--amp -6]     portante a TX LO + khz, ciclica dalla DDR (5b)
    py tx_ddr.py file onda.cf32 433.92 [--R 16] [--loop]         file complex64 (I/Q float, fs = fs_in), 5b
    py tx_ddr.py stream onda.cf32 433.92 [--R 16] [--loop]       come sopra ma in flusso con controllo di flusso (5c)
    py tx_ddr.py status                                          contatori del firmware e del PL
    py tx_ddr.py off

Da programma:  t = TxDdr(sdr);  t.play(iq, loop=True, duc=DucConfig(R=16));  ...  t.stop()
"""
from __future__ import annotations

import argparse
import socket
import struct
import sys
import time
from dataclasses import replace

import numpy as np

import tx_engine as T
from lsdr_net import LibreSDR

PORT = 50002
MAGIC = 0x5854
T_WRITE, T_STREAM, T_RESET = 1, 2, 3
HDR = 16
PAYLOAD = 1456                       # 1472 - 16, multiplo di 8
TXBUF_ADDR, TXBUF_SIZE = 0x2C000000, 0x10000000
CMD_TX_STATUS = 0x40
DMA_CTRL, DMA_BASE, DMA_LEN, DMA_PROD, DMA_CONS, DMA_STATUS = 0x040, 0x044, 0x048, 0x04C, 0x050, 0x054
MODE_ONCE, MODE_LOOP, MODE_STREAM = 0, 1, 2
BURST = 128                          # byte per burst del PL: base e lunghezza sono multipli di 128
STATUS_KEYS = ("pkts", "bytes", "bad", "gaps", "overflow", "last_seq", "queued", "prod", "cons", "dma_status",
               "dma_ctrl", "tx_status")


def to_int16(iq, amp_db: float = 0.0) -> np.ndarray:
    """complesso (full scale = 1.0) oppure array (n, 2) -> int16 intercalato I, Q, saturato."""
    a = np.asarray(iq)
    if np.iscomplexobj(a):
        x = np.empty(a.size * 2, np.float64)
        x[0::2], x[1::2] = a.real, a.imag
    else:
        x = np.asarray(a, np.float64).reshape(-1)
    return np.clip(np.round(x * 32767.0 * 10 ** (amp_db / 20)), -32768, 32767).astype("<i2")


class UdpSink:
    """Invio dei datagrammi alla porta 50002 con un po' di cadenza (il firmware lavora a polling)."""

    def __init__(self, ip: str, rate_mbs: float = 60.0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8 << 20)
        self.addr = (ip, PORT)
        self.spb = 1.0 / (rate_mbs * 1e6)        # secondi per byte
        self._t = time.perf_counter()

    def send(self, data: bytes) -> None:
        now = time.perf_counter()
        if self._t > now + 0.002:                # in anticipo: aspetta (attesa attiva: sleep() e' grossolano su Windows)
            while time.perf_counter() < self._t - 0.0005:
                pass
        self._t = max(self._t, now - 0.005) + len(data) * self.spb
        self.sock.sendto(data, self.addr)

    def close(self):
        self.sock.close()


class TxDdr:
    def __init__(self, sdr: LibreSDR, send=None, rate_mbs: float = 60.0):
        self.sdr = sdr
        self._own = send is None
        self.sink = UdpSink(sdr.addr[0], rate_mbs) if send is None else None
        self._send = send or self.sink.send
        self.seq = 0
        self.queued = 0
        self.ring = 0

    # ---- basso livello ----
    def _dg(self, typ: int, offset: int, data: bytes = b"") -> None:
        self._send(struct.pack("<HBBIII", MAGIC, typ, 0, self.seq & 0xFFFFFFFF, offset & 0xFFFFFFFF, 0) + data)
        self.seq += 1

    def _reg(self, off: int) -> int:
        return self.sdr.rd(T.TXD + off)

    def _wreg(self, off: int, v: int) -> None:
        self.sdr.wr(T.TXD + off, v & 0xFFFFFFFF)

    def status(self) -> dict:
        w = struct.unpack("<12I", self.sdr.call(CMD_TX_STATUS, timeout=1.0))
        d = dict(zip(STATUS_KEYS, w))
        d["dma_active"] = bool(d["dma_status"] & 1)
        d["dma_done"] = bool(d["dma_status"] & 2)
        d["dma_err"] = bool(d["dma_status"] & 4)
        d["starved"] = d["dma_status"] >> 16
        return d

    def stop(self) -> None:
        T.tx_off(self.sdr)
        self._wreg(DMA_CTRL, 0)

    # ---- 5b: forma d'onda in DDR ----
    def load(self, data: bytes, offset: int = 0, retries: int = 3) -> None:
        """Scrive 'data' nel buffer TX all'offset dato e controlla che il firmware l'abbia ricevuto tutto."""
        if len(data) % 4 or offset % 4 or offset + len(data) > TXBUF_SIZE:
            raise ValueError("dati o offset non validi")
        for attempt in range(retries + 1):
            before = self.status()
            for p in range(0, len(data), PAYLOAD):
                self._dg(T_WRITE, offset + p, data[p:p + PAYLOAD])
            time.sleep(0.02 + len(data) / 50e6 * 0.2)
            after = self.status()
            if after["bytes"] - before["bytes"] == len(data) and after["gaps"] == before["gaps"] \
                    and after["bad"] == before["bad"]:
                return
        raise IOError("caricamento non riuscito: ricevuti %d byte su %d (salti %d, errati %d)" %
                      (after["bytes"] - before["bytes"], len(data), after["gaps"] - before["gaps"],
                       after["bad"] - before["bad"]))

    def play(self, iq, loop: bool = True, duc: T.DucConfig | None = None, amp_db: float = 0.0) -> dict:
        """Carica i campioni e li riproduce. In modo ciclico la lunghezza viene portata a un multiplo di 32 campioni
        (128 byte): per un segnale periodico usare un numero di campioni multiplo di 32."""
        x = to_int16(iq, amp_db)
        n = len(x) // 2
        if loop:
            n -= n % 32
            if n < 32:
                raise ValueError("servono almeno 32 campioni")
            x = x[:2 * n]
        else:
            pad = (-n) % 32
            if pad or n < 32:
                x = np.concatenate([x, np.zeros(2 * (pad or 32 - n), "<i2")])
                n = len(x) // 2
        data = x.tobytes()
        self._wreg(DMA_CTRL, 0)
        self.load(data, 0)
        self._wreg(DMA_BASE, TXBUF_ADDR)
        self._wreg(DMA_LEN, len(data))
        self._wreg(DMA_CTRL, 1 | ((MODE_LOOP if loop else MODE_ONCE) << 1))
        time.sleep(0.005)
        cfg = replace(duc or T.DucConfig(), src="ddr")
        r = T.apply_duc(self.sdr, cfg)
        r["samples"] = n
        return r

    # ---- 5c: flusso con controllo di flusso ----
    def stream_open(self, duc: T.DucConfig | None = None, ring_bytes: int = 1 << 24) -> dict:
        if ring_bytes & (ring_bytes - 1) or ring_bytes < 4096 or ring_bytes > TXBUF_SIZE:
            raise ValueError("ring_bytes deve essere una potenza di 2 (4 KB .. 256 MB)")
        self._wreg(DMA_CTRL, 0)
        self._dg(T_RESET, 0)
        time.sleep(0.01)
        self.queued = 0
        self.ring = ring_bytes
        self._wreg(DMA_BASE, TXBUF_ADDR)
        self._wreg(DMA_LEN, ring_bytes)
        self._cfg = replace(duc or T.DucConfig(), src="ddr")
        self._started = False
        return {"ring": ring_bytes}

    def stream_write(self, iq, amp_db: float = 0.0, timeout: float = 5.0) -> int:
        """Accoda campioni (bloccante finche' c'e' spazio). Al primo riempimento a meta' parte la riproduzione."""
        x = to_int16(iq, amp_db)
        data = x.tobytes()
        data = data[:len(data) - len(data) % 8]
        pos, t_end = 0, time.perf_counter() + timeout
        while pos < len(data):
            st = self.status()
            free = self.ring - ((self.queued - st["cons"]) & 0xFFFFFFFF) - 8192
            if free < 8:
                if time.perf_counter() > t_end:
                    raise TimeoutError("buffer di flusso pieno: la DUC non consuma")
                time.sleep(0.002)
                continue
            t_end = time.perf_counter() + timeout
            n = min(free, len(data) - pos) // 8 * 8
            for p in range(pos, pos + n, PAYLOAD):
                self._dg(T_STREAM, 0, data[p:min(p + PAYLOAD, pos + n)])
            self.queued = (self.queued + n) & 0xFFFFFFFF
            pos += n
            if not self._started and ((self.queued - 0) >= self.ring // 2 or pos >= len(data)):
                self._start_stream()
        return pos // 4

    def _start_stream(self) -> None:
        time.sleep(0.02)
        self._wreg(DMA_CTRL, 1 | (MODE_STREAM << 1))
        time.sleep(0.005)
        T.apply_duc(self.sdr, self._cfg)
        self._started = True

    def stream_flush(self) -> None:
        if not getattr(self, "_started", False):
            self._start_stream()


def _load_cf32(path: str) -> np.ndarray:
    return np.fromfile(path, np.complex64)


def main() -> int:
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("cmd", choices=("tone", "file", "stream", "status", "off"))
    ap.add_argument("a", nargs="?", help="tone: MHz del TX LO / file: percorso")
    ap.add_argument("b", nargs="?", type=float, help="file/stream: MHz del TX LO")
    ap.add_argument("--khz", type=float, default=100.0, help="tone: offset dal TX LO")
    ap.add_argument("--R", type=int, default=16)
    ap.add_argument("--nohb", action="store_true")
    ap.add_argument("--amp", type=float, default=-6.0)
    ap.add_argument("--atten", type=float, default=30.0)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--ip", default="192.168.50.2")
    a = ap.parse_args()
    sdr = LibreSDR(a.ip)
    t = TxDdr(sdr)
    if a.cmd == "status":
        for k, v in t.status().items():
            print("%-12s %s" % (k, v))
        return 0
    if a.cmd == "off":
        t.stop()
        sdr.set_tx_atten(0, 89750)
        print("TX spento")
        return 0
    lo = float(a.a if a.cmd == "tone" else a.b)
    st = sdr.ad_status()
    if not st["ready"] or not st["fdd"]:
        print("Inizializzazione AD9363 in FDD e taratura LVDS (qualche secondo)...")
        sdr.ad_init(fdd=True)
        sdr.set_rate(T.FS_AD)
        sdr.tune()
    sdr.set_tx_lo(lo * 1e6)
    sdr.set_tx_atten(0, int(a.atten * 1000))
    duc = T.DucConfig(R=a.R, hb=not a.nohb)
    fs_in = duc.fs_in()
    print("fs_in della DUC = %.3f kS/s" % (fs_in / 1e3))
    if a.cmd == "tone":
        n = 960
        f = round(a.khz * 1e3 / fs_in * n) * fs_in / n
        iq = np.exp(2j * np.pi * f / fs_in * np.arange(n)) * 10 ** (a.amp / 20)
        r = t.play(iq, loop=True, duc=duc)
        print("portante a %.6f MHz dalla DDR (ciclica, %d campioni)" % ((lo * 1e6 + f) / 1e6, r["samples"]))
    elif a.cmd == "file":
        iq = _load_cf32(a.a)
        r = t.play(iq, loop=a.loop, duc=duc, amp_db=a.amp)
        print("riprodotti %d campioni (%s)" % (r["samples"], "ciclico" if a.loop else "una volta"))
    else:
        iq = _load_cf32(a.a)
        t.stream_open(duc)
        t0 = time.perf_counter()
        sent = 0
        try:
            while True:
                for p in range(0, len(iq), 1 << 16):
                    sent += t.stream_write(iq[p:p + (1 << 16)], amp_db=a.amp)
                if not a.loop:
                    break
        except KeyboardInterrupt:
            pass
        t.stream_flush()
        print("accodati %d campioni in %.1f s" % (sent, time.perf_counter() - t0))
    time.sleep(0.3)
    s = t.status()
    print("firmware: pacchetti %d byte %d errati %d salti %d overflow %d | DMA attiva %s finita %s errore %s a secco %d" %
          (s["pkts"], s["bytes"], s["bad"], s["gaps"], s["overflow"], s["dma_active"], s["dma_done"], s["dma_err"], s["starved"]))
    d = T.duc_status(sdr)
    print("DUC: in funzione %s, saturazioni FIR/HB/CIC/mixer %s/%s/%s/%s, svuotamenti %d" %
          (d["running"], d["ovf_fir"], d["ovf_hb"], d["ovf_cic"], d["ovf_mix"], d["underruns"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
