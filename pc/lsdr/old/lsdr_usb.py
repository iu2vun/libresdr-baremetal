"""
lsdr_usb.py - canale USB verso il firmware LibreSDR bare-metal.

Protocollo (little endian), vedi fw/sw/bringup/src/lsdr_usb.h:
  richiesta : u16 magic 0x534C | u8 cmd | u8 seq | u32 addr | u32 count | payload
  risposta  : u16 magic 0x534C | u8 cmd | u8 seq | u32 status | u32 nbytes | payload
Gli indirizzi sono offset in byte nella finestra PL (base 0x43C00000, 256 KB).

Dipendenze (Windows):  pip install pyusb libusb-package
"""
import struct
import time

VID, PID = 0x1209, 0x0001
EP_OUT, EP_IN = 0x01, 0x81
EP_STREAM = 0x82
MAGIC = 0x534C
HDR = 12
MAX_RD_WORDS = 2048
MAX_WR_WORDS = 120
WINDOW = 0x80000

CMD_PING, CMD_INFO = 0x01, 0x02
CMD_REG_READ, CMD_REG_WRITE = 0x10, 0x11
CMD_REG_READ_FIXED, CMD_REG_WRITE_FIXED = 0x12, 0x13
CMD_STREAM_START, CMD_STREAM_STOP, CMD_STREAM_STATUS = 0x20, 0x21, 0x22

ST_NAMES = {0: "OK", 1: "comando sconosciuto", 2: "indirizzo non valido",
            3: "lunghezza non valida", 4: "magic errato",
            5: "streaming precedente ancora in coda (leggere EP 0x82 fino al vuoto)",
            6: "avvio dello streaming fallito (AD9363 inizializzato? DATA_CLK presente?)"}

# streaming (vedi fw/hw/rtl/lsdr_stream.v)
IQ_8, IQ_16, IQ_32 = 0, 1, 2
SRC_RX1, SRC_RX2, SRC_MIX, SRC_CIC, SRC_FIR, SRC_OUT = 1, 2, 3, 4, 5, 6
PKT_MAGIC, PKT_IQ, PKT_TRACE = 0x534C, 1, 2

# registri noti (offset)
REG_ID = 0x000           # 0x4C534452 "LSDR"
REG_VERSION = 0x004
REG_BUILD = 0x008
REG_SCRATCH = 0x00C
ADIF_BASE = 0x1000       # ADIF_ID = 0x41444946 "ADIF"
ADIF_CAP_BASE = 0x20000


class LsdrError(Exception):
    pass


def build_request(cmd, seq, addr, count, payload=b""):
    return struct.pack("<HBBII", MAGIC, cmd, seq, addr, count) + payload


def parse_response(raw):
    """-> (cmd, seq, status, payload)"""
    if len(raw) < HDR:
        raise LsdrError("risposta troppo corta (%d byte)" % len(raw))
    magic, cmd, seq, status, nbytes = struct.unpack_from("<HBBII", raw, 0)
    if magic != MAGIC:
        raise LsdrError("magic errato nella risposta: 0x%04X" % magic)
    payload = bytes(raw[HDR:HDR + nbytes])
    if len(payload) != nbytes:
        raise LsdrError("payload incompleto: %d/%d" % (len(payload), nbytes))
    return cmd, seq, status, payload


class LsdrUsb:
    def __init__(self, transport=None, timeout_ms=1000):
        """transport: oggetto con write(bytes) e read(maxlen)->bytes (per i test).
        Se None usa pyusb sul dispositivo VID/PID."""
        # sequenza di partenza casuale: una risposta rimasta in coda da un'esecuzione
        # precedente non puo' essere scambiata per quella giusta
        self.seq = int.from_bytes(__import__("os").urandom(1), "little")
        self.timeout = timeout_ms
        self.dev = None
        self._t = transport
        if transport is None:
            self._open_usb()

    # -- trasporto pyusb ------------------------------------------------
    def _open_usb(self):
        import usb.core
        import usb.util
        backend = None
        try:
            import libusb_package
            backend = libusb_package.get_libusb1_backend()
        except Exception:
            pass
        dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend)
        if dev is None:
            raise LsdrError("dispositivo %04X:%04X non trovato" % (VID, PID))
        dev.set_configuration()
        self.dev = dev
        self._drain()

    def _drain(self):
        """Scarta risposte rimaste in coda sull'EP IN (per esempio da un'esecuzione
        precedente interrotta): legge con timeout breve finche' non arriva piu' nulla."""
        import usb.core
        for _ in range(64):
            try:
                self.dev.read(EP_IN, 4096, 50)
            except usb.core.USBTimeoutError:
                return
            except usb.core.USBError:
                return

    def _write(self, data):
        if self._t:
            return self._t.write(data)
        self.dev.write(EP_OUT, data, self.timeout)

    def _read(self, maxlen):
        if self._t:
            return self._t.read(maxlen)
        # lettura multiplo di 512: la risposta termina con pacchetto corto o ZLP
        return bytes(self.dev.read(EP_IN, maxlen, self.timeout))

    def close(self):
        if self.dev is not None:
            import usb.util
            usb.util.dispose_resources(self.dev)
            self.dev = None

    # -- primitive ------------------------------------------------------
    def _xfer(self, cmd, addr=0, count=0, payload=b"", maxresp=HDR + MAX_RD_WORDS * 4):
        self.seq = (self.seq + 1) & 0xFF
        self._write(build_request(cmd, self.seq, addr, count, payload))
        # buffer multiplo di 512 e sempre piu' grande della risposta massima: se la risposta e'
        # un multiplo esatto di 512 il firmware chiude con un pacchetto a lunghezza zero (ZLP),
        # che deve terminare QUESTA lettura. Con un buffer della stessa misura la lettura finiva
        # sul pacchetto pieno e lo ZLP restava in coda, letto dalla richiesta successiva (0 byte).
        rl = (maxresp // 512 + 1) * 512
        # risposte vecchie (seq diverso) rimaste in coda vengono scartate
        rcmd = rseq = -1
        for _ in range(8):
            raw = self._read(rl)
            if len(raw) == 0:
                continue                    # ZLP isolato
            rcmd, rseq, status, data = parse_response(raw)
            if rseq == self.seq and rcmd == cmd:
                break
        else:
            raise LsdrError("risposta fuori sequenza (cmd %02X seq %d)" % (rcmd, rseq))
        if status != 0:
            raise LsdrError("errore dispositivo: %s" % ST_NAMES.get(status, status))
        return data

    # -- API ------------------------------------------------------------
    def ping(self, payload=b""):
        if len(payload) > 500:
            raise ValueError("payload max 500 byte")
        data = self._xfer(CMD_PING, 0, len(payload), payload, maxresp=HDR + len(payload))
        if data != payload:
            raise LsdrError("eco diverso dal payload inviato")
        return True

    def info(self):
        d = self._xfer(CMD_INFO, maxresp=HDR + 20)
        magic, ver, maxrd, window, maxwr = struct.unpack("<5I", d)
        if magic != 0x5244534C:
            raise LsdrError("INFO: magic errato 0x%08X" % magic)
        return dict(proto=ver, max_read_words=maxrd, window=window, max_write_words=maxwr)

    def read(self, addr, count=1):
        """Legge 'count' parole a partire da addr (anche > 2048: spezzato)."""
        out = []
        while count > 0:
            n = min(count, MAX_RD_WORDS)
            d = self._xfer(CMD_REG_READ, addr, n, maxresp=HDR + n * 4)
            out.extend(struct.unpack("<%dI" % n, d))
            addr += n * 4
            count -= n
        return out

    def read32(self, addr):
        return self.read(addr, 1)[0]

    def write(self, addr, words):
        words = list(words)
        i = 0
        while i < len(words):
            chunk = words[i:i + MAX_WR_WORDS]
            self._xfer(CMD_REG_WRITE, addr + i * 4, len(chunk),
                       struct.pack("<%dI" % len(chunk), *chunk), maxresp=HDR)
            i += len(chunk)

    def write32(self, addr, value):
        self.write(addr, [value & 0xFFFFFFFF])

    def read_fixed(self, addr, count):
        out = []
        while count > 0:
            n = min(count, MAX_RD_WORDS)
            d = self._xfer(CMD_REG_READ_FIXED, addr, n, maxresp=HDR + n * 4)
            out.extend(struct.unpack("<%dI" % n, d))
            count -= n
        return out


    # -- streaming --------------------------------------------------------
    def stream_start(self, src=SRC_RX1, fmt=IQ_16, shift=11, log2w=10, iq=True, trace_decim=0):
        """Avvia lo streaming: campioni I/Q dalla sorgente del router 'src' (fmt IQ_8/IQ_16/IQ_32,
        scorrimento 'shift' per 8/16 bit, pacchetti da 2^log2w parole da 64 bit) e, se trace_decim > 0,
        una traccia dell'FFT ogni trace_decim blocchi (l'FFT va configurata a parte)."""
        ctrl = (1 if iq else 0) | (2 if trace_decim else 0) | (fmt << 2) | (shift << 4) | (log2w << 12)
        payload = struct.pack("<3I", ctrl, max(1, trace_decim), src)
        for _ in range(50):
            try:
                self._xfer(CMD_STREAM_START, 0, 3, payload, maxresp=HDR)
                return
            except LsdrError as e:
                if "ancora in coda" not in str(e):
                    raise
                self.stream_drain(0.1)

    def stream_stop(self):
        self._xfer(CMD_STREAM_STOP, maxresp=HDR)

    def stream_status(self):
        d = self._xfer(CMD_STREAM_STATUS, maxresp=HDR + 48)
        keys = ("on", "wp", "usb_sent", "usb_done", "inflight", "pl_pkts", "iq_drop", "tr_drop",
                "iq_pkts", "tr_pkts", "pl_status", "usb_err")
        return dict(zip(keys, struct.unpack("<12I", d)))

    def stream_read(self, maxlen=1 << 18, timeout_ms=1000):
        """Una lettura dall'EP dello streaming (bytes; vuoto se scade il tempo)."""
        import usb.core
        try:
            return bytes(self.dev.read(EP_STREAM, maxlen, timeout_ms))
        except usb.core.USBTimeoutError:
            return b""

    def stream_drain(self, seconds=0.2):
        """Scarta i dati dello streaming ancora in arrivo (dopo stream_stop)."""
        t_end = time.perf_counter() + seconds
        while time.perf_counter() < t_end:
            if not self.stream_read(1 << 18, 50):
                break


class StreamParser:
    """Divide il flusso di byte in pacchetti e controlla sequenza e continuita'.
    feed(bytes) -> lista di pacchetti: dict(type, seq, drops, ...) con:
      I/Q:     ts (indice del primo campione), fmt, shift, src, iq (numpy complex64, valori interi)
      traccia: blk (blocco FFT), n (blocchi accumulati), mode, log2n, db (numpy float32, 1/256 dB -> dB)
    Contatori: n_iq, n_tr, lost_iq, lost_tr, seq_err, gap_err, bytes."""

    def __init__(self, trace_decim=1):
        import numpy as np
        self.np = np
        self.buf = bytearray()
        self.seq = None
        self.next_ts = None
        self.next_blk = None
        self.decim = max(1, trace_decim)
        self.n_iq = self.n_tr = self.lost_iq = self.lost_tr = self.seq_err = self.gap_err = 0
        self.bytes = 0

    def feed(self, data):
        np = self.np
        self.buf += data
        self.bytes += len(data)
        out = []
        while len(self.buf) >= 32:
            w0, w1, w2, w3 = struct.unpack_from("<4Q", self.buf, 0)
            if w0 & 0xFFFF != PKT_MAGIC:
                raise LsdrError("flusso non allineato: intestazione non valida")
            typ, flags, length = (w0 >> 16) & 0xFF, (w0 >> 24) & 0xFF, w0 >> 32
            if len(self.buf) < length:
                break
            seq, drops = w1 & 0xFFFFFFFF, w1 >> 32
            if self.seq is not None and seq != (self.seq + 1) & 0xFFFFFFFF:
                self.seq_err += 1
            self.seq = seq
            pay = bytes(self.buf[32:length])
            del self.buf[:length]
            p = dict(type=typ, seq=seq, drops=drops)
            if typ == PKT_IQ:
                fmt, shift, src = w3 & 0xFF, (w3 >> 8) & 0xFF, (w3 >> 16) & 0x1F
                nsmp = w3 >> 32
                dt = {IQ_8: np.int8, IQ_16: np.int16, IQ_32: np.int32}[fmt]
                v = np.frombuffer(pay, dtype=dt).astype(np.float32)
                p.update(ts=w2, fmt=fmt, shift=shift, src=src, iq=(v[0::2] + 1j * v[1::2]).astype(np.complex64))
                if self.next_ts is not None and w2 != self.next_ts + drops * nsmp:
                    self.gap_err += 1
                if self.n_iq:
                    self.lost_iq += drops
                self.next_ts = w2 + nsmp
                self.n_iq += 1
            elif typ == PKT_TRACE:
                blk, n = w2 & 0xFFFFFFFF, (w2 >> 32) & 0xFFFF
                p.update(blk=blk, n=n, mode=(w3 >> 4) & 7, log2n=w3 & 0xF,
                         db=np.frombuffer(pay, dtype=np.uint16).astype(np.float32) / 256.0)
                if self.next_blk is not None and blk != self.next_blk + drops * self.decim:
                    self.gap_err += 1
                if self.n_tr:
                    self.lost_tr += drops
                self.next_blk = blk + self.decim
                self.n_tr += 1
            out.append(p)
        return out


def stream_test(seconds=5.0, src=SRC_RX1, fmt=IQ_16, shift=11, log2w=10, trace_decim=0, iq=True):
    """Misura lo streaming USB: velocita', pacchetti persi, errori di sequenza e continuita'."""
    import numpy as np
    dev = LsdrUsb()
    dev.stream_start(src=src, fmt=fmt, shift=shift, log2w=log2w, iq=iq, trace_decim=trace_decim)
    par = StreamParser(trace_decim)
    peak = 0.0
    t0 = time.perf_counter()
    first = None
    while time.perf_counter() - t0 < seconds:
        d = dev.stream_read(1 << 20, 1000)
        if not d:
            continue
        if first is None:
            first = time.perf_counter()
        for p in par.feed(d):
            if p["type"] == PKT_IQ:
                peak = max(peak, float(np.max(np.abs(p["iq"]))))
    t1 = time.perf_counter()
    dev.stream_stop()
    dev.stream_drain(0.3)
    st = dev.stream_status()
    dev.close()
    dt = t1 - (first or t0)
    print("streaming %.1f s: %.2f MB/s, pacchetti I/Q %d (persi %d), tracce %d (perse %d), "
          "errori di sequenza %d, di continuita' %d, ampiezza massima %.0f" %
          (dt, par.bytes / dt / 1e6, par.n_iq, par.lost_iq, par.n_tr, par.lost_tr, par.seq_err, par.gap_err, peak))
    print("stato dispositivo:", st)
    return par


def selftest():
    """Prova con la scheda collegata alla USB-C #2."""
    dev = LsdrUsb()
    print("dispositivo trovato: %04X:%04X, velocita %s" % (VID, PID, getattr(dev.dev, "speed", "?")))
    print("INFO:", dev.info())

    for n in (0, 1, 63, 64, 65, 255, 256, 500):
        dev.ping(bytes((i * 7 + n) & 0xFF for i in range(n)))
    print("PING eco 0..500 byte: OK")

    idr = dev.read32(REG_ID)
    print("lsdr_base ID  = 0x%08X %s" % (idr, "OK" if idr == 0x4C534452 else "ERRATO"))
    ver = dev.read32(REG_VERSION)
    print("versione PL   = %d.%d, build %d" % (ver >> 16, ver & 0xFFFF, dev.read32(REG_BUILD)))
    ida = dev.read32(ADIF_BASE)
    print("ADIF ID       = 0x%08X %s" % (ida, "OK" if ida == 0x41444946 else "ERRATO"))

    dev.write32(REG_SCRATCH, 0xA5A5C3C3)
    ok = dev.read32(REG_SCRATCH) == 0xA5A5C3C3
    dev.write32(REG_SCRATCH, 0x5A5A3C3C)
    ok &= dev.read32(REG_SCRATCH) == 0x5A5A3C3C
    print("scratch scrittura/lettura:", "OK" if ok else "ERRORE")

    # throughput: lettura della memoria di cattura (16384 parole = 64 KB)
    t0 = time.perf_counter()
    nrep = 16
    for _ in range(nrep):
        dev.read(ADIF_CAP_BASE, 16384)
    dt = time.perf_counter() - t0
    print("lettura 64 KB x%d: %.2f MB/s" % (nrep, nrep * 65536 / dt / 1e6))
    dev.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "stream":
        # py lsdr_usb.py stream [secondi] [formato 0/1/2] [log2 parole] [decimazione tracce]
        a = [float(x) for x in sys.argv[2:]]
        stream_test(seconds=a[0] if len(a) > 0 else 5.0, fmt=int(a[1]) if len(a) > 1 else IQ_16,
                    log2w=int(a[2]) if len(a) > 2 else 10, trace_decim=int(a[3]) if len(a) > 3 else 0)
    else:
        selftest()
