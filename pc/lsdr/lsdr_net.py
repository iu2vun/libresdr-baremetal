"""Libreria PC per la LibreSDR bare-metal via Ethernet (UDP, protocollo versione 3).

Uso come modulo:
    from lsdr_net import LibreSDR
    sdr = LibreSDR("192.168.50.2")
    print(sdr.info())
    sdr.ad_init(); sdr.tune(); sdr.set_rx_lo(100_000_000)

Prova da riga di comando (Windows):
    py lsdr_net.py test [ip]        prove di base, senza toccare l'AD9363
    py lsdr_net.py test-ad [ip]     anche init AD9363, taratura LVDS, LO, rate, stato
    py lsdr_net.py stream [secondi] [formato 8/12/16/32] [sorgente 1, 4..6] [log2 parole 6..10] [tracce M] [ip]
                                    streaming su UDP: banda, perdite, sequenza e continuita'
    py lsdr_net.py map [ip]         mappa dei blocchi del PL (ID, versione, CAPS di ogni pagina)
"""
import os
import socket
import threading
import struct
import sys
import time

MAGIC = 0x534C
HDR = 12
PORT = 50000
WINDOW = 0x80000

CMD_PING, CMD_INFO, CMD_STATS, CMD_MAP = 0x01, 0x02, 0x03, 0x04
CMD_RD, CMD_WR, CMD_RD_FIX, CMD_WR_FIX = 0x10, 0x11, 0x12, 0x13
CMD_AD_INIT, CMD_AD_RX_LO, CMD_AD_TX_LO, CMD_AD_RATE = 0x30, 0x31, 0x32, 0x33
CMD_AD_RX_BW, CMD_AD_TX_BW, CMD_AD_GC, CMD_AD_GAIN, CMD_AD_ATTEN = 0x34, 0x35, 0x36, 0x37, 0x38
CMD_AD_STATUS, CMD_AD_SPI_RD, CMD_AD_SPI_WR, CMD_TUNE = 0x39, 0x3A, 0x3B, 0x3C
CMD_STREAM_START, CMD_STREAM_STOP, CMD_STREAM_STATUS = 0x20, 0x21, 0x22

# streaming: formati, sorgenti del router, pacchetti del PL (rtl/lsdr_stream.v)
IQ_8, IQ_16, IQ_32, IQ_12 = 0, 1, 2, 3     # IQ_12: 12+12 bit impacchettati, 3 byte/campione (PL 0.5)
SRC_RX1, SRC_RX2, SRC_MIX, SRC_CIC, SRC_FIR, SRC_OUT = 1, 2, 3, 4, 5, 6
PKT_MAGIC, PKT_IQ, PKT_TRACE = 0x534C, 1, 2
DG_HDR = 16                       # intestazione dei datagrammi dello streaming (lsdr_strnet.h)
DG_NONE = 0xFFFFFFFF

STATUS = {0: "OK", 1: "comando non valido", 2: "indirizzo non valido", 3: "lunghezza non valida",
          4: "magic errato", 5: "occupato", 6: "errore del driver", 7: "AD9363 non inizializzato",
          8: "argomento non valido"}

# registri PL usati dalle prove
REG_ID, REG_VERSION, REG_BUILD, REG_SCRATCH = 0x000, 0x004, 0x008, 0x00C
BLOCK_IDS = {0x0000: ("lsdr_base", 0x4C534452), 0x1000: ("ADIF", 0x41444946), 0x2000: ("DSP", 0x44535030),
             0x3000: ("router", 0x52545230), 0x4000: ("FFT", 0x46465430), 0x5000: ("streaming", 0x53545230)}


class LsdrError(Exception):
    def __init__(self, cmd, status, code=None):
        self.cmd, self.status, self.code = cmd, status, code
        msg = "comando 0x%02x: %s" % (cmd, STATUS.get(status, "stato %d" % status))
        if code is not None:
            msg += " (codice %d)" % code
        super().__init__(msg)


class LibreSDR:
    def __init__(self, ip="192.168.50.2", port=PORT, timeout=0.2, retries=5):
        self.addr = (ip, port)
        self.timeout = timeout
        self.retries = retries
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.seq = int.from_bytes(os.urandom(1), "little")
        self.retransmits = 0
        self.max_rd = 360
        self.max_wr = 365
        self._drain()

    def close(self):
        self.sock.close()

    def _drain(self):
        self.sock.setblocking(False)
        try:
            while True:
                self.sock.recvfrom(2048)
        except (BlockingIOError, OSError):
            pass
        self.sock.setblocking(True)

    # --- trasporto ---------------------------------------------------------
    def xfer(self, cmd, addr=0, count=0, payload=b"", timeout=None, retries=None):
        """Invia una richiesta e restituisce (status, payload della risposta)."""
        self.seq = (self.seq + 1) & 0xFF
        req = struct.pack("<HBBII", MAGIC, cmd, self.seq, addr & 0xFFFFFFFF, count & 0xFFFFFFFF) + payload
        tmo = self.timeout if timeout is None else timeout
        tries = (self.retries if retries is None else retries) + 1
        for attempt in range(tries):
            if attempt:
                self.retransmits += 1
            self.sock.sendto(req, self.addr)
            deadline = time.perf_counter() + tmo
            while True:
                left = deadline - time.perf_counter()
                if left <= 0:
                    break
                self.sock.settimeout(left)
                try:
                    rsp, src = self.sock.recvfrom(2048)
                except socket.timeout:
                    break
                if src[0] != self.addr[0] or len(rsp) < HDR:
                    continue
                magic, rcmd, rseq, status, nbytes = struct.unpack_from("<HBBII", rsp)
                if magic != MAGIC or rcmd != cmd or rseq != self.seq:
                    continue                    # risposta vecchia o di un altro comando
                if HDR + nbytes > len(rsp):
                    raise IOError("risposta troncata (%d byte, attesi %d)" % (len(rsp), HDR + nbytes))
                return status, rsp[HDR:HDR + nbytes]
        raise TimeoutError("nessuna risposta da %s:%d al comando 0x%02x dopo %d tentativi" %
                           (self.addr[0], self.addr[1], cmd, tries))

    def call(self, cmd, addr=0, count=0, payload=b"", **kw):
        status, data = self.xfer(cmd, addr, count, payload, **kw)
        if status != 0:
            code = struct.unpack("<i", data[:4])[0] if status == 6 and len(data) >= 4 else None
            raise LsdrError(cmd, status, code)
        return data

    # --- generali ------------------------------------------------------------
    def ping(self, data=b""):
        return self.call(CMD_PING, 0, len(data), data)

    def info(self):
        w = struct.unpack("<8I", self.call(CMD_INFO))
        if w[0] != 0x5244534C:
            raise IOError("INFO: magic 0x%08x" % w[0])
        self.max_rd, self.max_wr = w[2], w[4]
        return {"proto": w[1], "max_rd": w[2], "window": w[3], "max_wr": w[4],
                "fw": "%d.%d" % (w[5] >> 8, w[5] & 0xFF), "pl_version": "%d.%d" % (w[6] >> 16, w[6] & 0xFFFF),
                "pl_build": "%d" % w[7]}

    def stats(self):
        k = ("requests", "duplicates", "errors", "rx_frames", "rx_udp", "tx_udp", "tx_full", "ping")
        return dict(zip(k, struct.unpack("<8I", self.call(CMD_STATS))))

    def pl_map(self):
        """Mappa dei blocchi del PL (firmware >= 0.15, PL lsdr_base >= 0.4): lista di dict con offset, size,
        kind ('registri' o 'memoria'), tag, e per le pagine di registri id, version, caps. [] se assente."""
        try:
            data = self.call(CMD_MAP)
        except LsdrError as e:
            if e.status in (1, 7):          # comando sconosciuto (firmware vecchio) o PL senza mappa
                return []
            raise
        n = struct.unpack("<I", data[:4])[0]
        out = []
        for k in range(n):
            off, size, kind, tag, pid, ver, caps = struct.unpack("<7I", data[4 + 28 * k: 32 + 28 * k])
            out.append({"offset": off, "size": size, "kind": "registri" if kind & 0xFF == 1 else "memoria",
                        "tag": tag.to_bytes(4, "big").decode("ascii", "replace"), "id": pid,
                        "version": ver, "caps": caps})
        return out

    # --- registri PL -------------------------------------------------------------
    def rd(self, addr):
        return struct.unpack("<I", self.call(CMD_RD, addr, 1))[0]

    def wr(self, addr, value):
        self.call(CMD_WR, addr, 1, struct.pack("<I", value & 0xFFFFFFFF))

    def rd_block(self, addr, n):
        """n parole a indirizzi crescenti, spezzate in richieste da max_rd parole."""
        out = []
        while n > 0:
            k = min(n, self.max_rd)
            out.extend(struct.unpack("<%dI" % k, self.call(CMD_RD, addr, k)))
            addr += 4 * k
            n -= k
        return out

    def wr_block(self, addr, words):
        i = 0
        while i < len(words):
            k = min(len(words) - i, self.max_wr)
            self.call(CMD_WR, addr + 4 * i, k, struct.pack("<%dI" % k, *[w & 0xFFFFFFFF for w in words[i:i + k]]))
            i += k

    def rd_fixed(self, addr, n):
        return list(struct.unpack("<%dI" % n, self.call(CMD_RD_FIX, addr, n)))

    def wr_fixed(self, addr, words):
        for i in range(0, len(words), self.max_wr):
            part = words[i:i + self.max_wr]
            self.call(CMD_WR_FIX, addr, len(part), struct.pack("<%dI" % len(part), *[w & 0xFFFFFFFF for w in part]))

    # --- AD9363 ------------------------------------------------------------------
    def ad_init(self, extended=True, fdd=True):
        """Inizializzazione (calibrazioni, qualche secondo). extended=True: driver in modo AD9361
        (LO 70 MHz-6 GHz, banda fino a 56 MHz, fuori specifica per l'AD9363); False: limiti AD9363."""
        self.call(CMD_AD_INIT, int(extended), int(fdd), timeout=15.0, retries=1)

    def tune(self, tx=False):
        """Taratura dei ritardi LVDS (RX con PRBS del chip, TX in loopback)."""
        self.call(CMD_TUNE, int(tx), 0, timeout=10.0, retries=1)

    def set_rx_lo(self, hz):
        self.call(CMD_AD_RX_LO, 0, 0, struct.pack("<Q", int(hz)), timeout=2.0)

    def set_tx_lo(self, hz):
        self.call(CMD_AD_TX_LO, 0, 0, struct.pack("<Q", int(hz)), timeout=2.0)

    def set_rate(self, hz):
        self.call(CMD_AD_RATE, 0, 0, struct.pack("<I", int(hz)), timeout=5.0, retries=2)

    def set_rx_bw(self, hz):
        self.call(CMD_AD_RX_BW, 0, 0, struct.pack("<I", int(hz)), timeout=5.0, retries=2)

    def set_tx_bw(self, hz):
        self.call(CMD_AD_TX_BW, 0, 0, struct.pack("<I", int(hz)), timeout=5.0, retries=2)

    def set_gc_mode(self, ch, mode):
        self.call(CMD_AD_GC, ch, 0, struct.pack("<I", mode), timeout=1.0)

    def set_rx_gain(self, ch, db):
        self.call(CMD_AD_GAIN, ch, 0, struct.pack("<i", int(db)), timeout=1.0)

    def set_tx_atten(self, ch, mdb):
        self.call(CMD_AD_ATTEN, ch, 0, struct.pack("<I", int(mdb)), timeout=1.0)

    def ad_status(self):
        w = struct.unpack("<21I", self.call(CMD_AD_STATUS, timeout=1.0))
        s32 = lambda v: v - (1 << 32) if v & 0x80000000 else v
        return {"ready": w[0], "mode": w[1], "fdd": w[2], "ensm": w[3],
                "rx_lo_hz": w[4] | (w[5] << 32), "tx_lo_hz": w[6] | (w[7] << 32),
                "rx_fs_hz": w[8], "tx_fs_hz": w[9], "rx_bw_hz": w[10], "tx_bw_hz": w[11],
                "gc_mode": (w[12], w[13]), "rx_gain_db": (s32(w[14]), s32(w[15])),
                "tx_atten_mdb": (w[16], w[17]), "rssi_db": (s32(w[18]) / 1000, s32(w[19]) / 1000),
                "temp_c": s32(w[20]) / 1000}

    def ad_spi_read(self, reg):
        return struct.unpack("<I", self.call(CMD_AD_SPI_RD, reg, 0, timeout=1.0))[0]

    def ad_spi_write(self, reg, val):
        self.call(CMD_AD_SPI_WR, reg, 0, struct.pack("<I", val), timeout=1.0)

    # --- streaming ---------------------------------------------------------------
    def stream_start(self, port, src=SRC_RX1, fmt=IQ_16, shift=11, log2w=10, iq=True, trace_decim=0):
        """Avvia lo streaming verso la porta UDP 'port' di questo PC: campioni I/Q dalla sorgente 'src'
        (fmt IQ_8/IQ_16/IQ_32, scorrimento per 8/16 bit, pacchetti da 2^log2w parole da 64 bit) e,
        se trace_decim > 0, una traccia dell'FFT ogni trace_decim blocchi."""
        ctrl = (1 if iq else 0) | (2 if trace_decim else 0) | (fmt << 2) | (shift << 4) | (log2w << 12)
        payload = struct.pack("<4I", ctrl, max(1, trace_decim), src, port)
        for _ in range(50):
            try:
                self.call(CMD_STREAM_START, 0, 4, payload, timeout=1.0)
                return
            except LsdrError as e:
                if e.status != 5:          # occupato: frame dello streaming precedente ancora in coda
                    raise
                time.sleep(0.01)
        raise IOError("streaming precedente non terminato")

    def stream_stop(self):
        self.call(CMD_STREAM_STOP, timeout=1.0)

    def stream_status(self):
        k = ("on", "wp", "sent", "acked", "datagrams", "inflight", "pl_pkts", "iq_drop", "tr_drop",
             "iq_pkts", "tr_pkts", "pl_status", "partial", "wrapped", "tx_full", "sync_err")
        return dict(zip(k, struct.unpack("<16I", self.call(CMD_STREAM_STATUS, timeout=1.0))))


def unpack_iq12(data):
    """Dati di un pacchetto 12+12 (campione k nei byte 3k..3k+2 = I[7:0], {Q[3:0], I[11:8]}, Q[11:4]) ->
    numpy complex64 con valori interi a 12 bit."""
    import numpy as np
    b = np.frombuffer(data, dtype=np.uint8)
    b = b[:len(b) - len(b) % 3].reshape(-1, 3).astype(np.int32)
    i = b[:, 0] | ((b[:, 1] & 0x0F) << 8)
    q = (b[:, 1] >> 4) | (b[:, 2] << 4)
    i = np.where(i >= 2048, i - 4096, i)
    q = np.where(q >= 2048, q - 4096, q)
    return (i.astype(np.float32) + 1j * q.astype(np.float32)).astype(np.complex64)


class StreamParser:
    """Divide il flusso di byte in pacchetti del PL e controlla sequenza e continuita'.
    feed(bytes) -> lista di pacchetti: dict(type, seq, drops, ...); con decode=True anche:
      I/Q:     ts (indice del primo campione), fmt, shift, src, iq (numpy complex64, valori interi)
      traccia: blk (blocco FFT), n (blocchi accumulati), mode, log2n, db (numpy float32 in dB)
    Contatori: n_iq, n_tr, lost_iq, lost_tr (persi nel PL), seq_err, gap_err, bytes.
    reset() dopo un buco nel flusso di rete: la continuita' riparte dal pacchetto successivo."""

    def __init__(self, trace_decim=1, decode=True, raw=False):
        self.decode = decode
        self.raw = raw                 # raw=True: p["raw"] = byte del payload dei pacchetti I/Q (da decodificare solo se servono)
        self.decim = max(1, trace_decim)
        self.buf = bytearray()
        self.n_iq = self.n_tr = self.lost_iq = self.lost_tr = self.seq_err = self.gap_err = 0
        self.bytes = 0
        self.reset()

    def reset(self):
        self.buf = bytearray()
        self.seq = self.next_ts = self.next_blk = None

    def feed(self, data):
        self.buf += data
        self.bytes += len(data)
        out = []
        pos = 0
        buf = self.buf
        while len(buf) - pos >= 32:
            w0, w1, w2, w3 = struct.unpack_from("<4Q", buf, pos)
            if w0 & 0xFFFF != PKT_MAGIC:
                raise IOError("flusso non allineato: intestazione non valida")
            typ, length = (w0 >> 16) & 0xFF, w0 >> 32
            if len(buf) - pos < length:
                break
            seq, drops = w1 & 0xFFFFFFFF, w1 >> 32
            if self.seq is not None and seq != (self.seq + 1) & 0xFFFFFFFF:
                self.seq_err += 1
            self.seq = seq
            p = dict(type=typ, seq=seq, drops=drops)
            if typ == PKT_IQ:
                fmt, nsmp = w3 & 0xFF, w3 >> 32
                if self.next_ts is not None and w2 != self.next_ts + drops * nsmp:
                    self.gap_err += 1
                if self.next_ts is not None:
                    self.lost_iq += drops
                self.next_ts = w2 + nsmp
                self.n_iq += 1
                p.update(ts=w2, fmt=fmt, shift=(w3 >> 8) & 0xFF, src=(w3 >> 16) & 0x1F, nsmp=nsmp)
                if self.raw:
                    p["raw"] = bytes(buf[pos + 32:pos + length])
                if self.decode:
                    import numpy as np
                    if fmt == IQ_12:
                        p["iq"] = unpack_iq12(bytes(buf[pos + 32:pos + length]))
                    else:
                        dt = {IQ_8: np.int8, IQ_16: np.int16, IQ_32: np.int32}[fmt]
                        v = np.frombuffer(bytes(buf[pos + 32:pos + length]), dtype=dt).astype(np.float32)
                        p["iq"] = (v[0::2] + 1j * v[1::2]).astype(np.complex64)
            elif typ == PKT_TRACE:
                blk, n = w2 & 0xFFFFFFFF, (w2 >> 32) & 0xFFFF
                if self.next_blk is not None and blk != self.next_blk + drops * self.decim:
                    self.gap_err += 1
                if self.next_blk is not None:
                    self.lost_tr += drops
                self.next_blk = blk + self.decim
                self.n_tr += 1
                p.update(blk=blk, n=n, mode=(w3 >> 4) & 7, log2n=w3 & 0xF)
                if self.decode:
                    import numpy as np
                    p["db"] = np.frombuffer(bytes(buf[pos + 32:pos + length]), dtype=np.uint16).astype(np.float32) / 256.0
            out.append(p)
            pos += length
        if pos:
            del buf[:pos]
        return out


class StreamRx:
    """Ricevitore dello streaming su UDP: rimette in fila i datagrammi per offset, conta le perdite di rete
    e si riaggancia al primo pacchetto completo dopo un buco. poll() -> pacchetti (vedi StreamParser)."""

    def __init__(self, port=0, rcvbuf=64 << 20, trace_decim=1, decode=True, bind_ip="", raw=False):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.bind((bind_ip, port))
        self.port = self.sock.getsockname()[1]
        self.rcvbuf = self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        self.parser = StreamParser(trace_decim, decode, raw)
        self.mem = bytearray(2048)
        self.mv = memoryview(self.mem)
        self._lk = threading.RLock()
        self.exp_off = 0
        self.exp_seq = 0
        self.synced = True
        self.dgrams = self.lost_dgrams = self.lost_bytes = self.late = 0
        self.net_bytes = 0

    def close(self):
        self.sock.close()

    def restart(self):
        """Da chiamare prima di ogni stream_start: la scheda riparte da offset e sequenza 0, e senza questo tutti i
        datagrammi del nuovo flusso risulterebbero 'late' e verrebbero scartati."""
        with self._lk:
            self._restart()

    def _restart(self):
        self.sock.setblocking(False)
        try:
            while True:                         # scarta i datagrammi rimasti nel buffer del flusso precedente
                self.sock.recv_into(self.mem)
        except (BlockingIOError, socket.timeout, OSError):
            pass
        self.sock.setblocking(True)
        self.exp_off = 0
        self.exp_seq = 0
        self.synced = True
        self.parser.reset()
        self.dgrams = self.lost_dgrams = self.lost_bytes = self.late = 0
        self.net_bytes = 0

    def poll(self, timeout=0.1, max_dgrams=20000):
        with self._lk:
            return self._poll(timeout, max_dgrams)

    def _poll(self, timeout, max_dgrams):
        out = []
        self.sock.settimeout(timeout)
        recv = self.sock.recv_into
        mem, mv = self.mem, self.mv
        for i in range(max_dgrams):
            try:
                n = recv(mem)
            except (socket.timeout, BlockingIOError):
                break
            if i == 0:
                self.sock.setblocking(False)
            if n < DG_HDR:
                continue
            seq, first, off = struct.unpack_from("<IIQ", mem, 0)
            dlen = n - DG_HDR
            self.dgrams += 1
            self.net_bytes += dlen
            if off < self.exp_off:
                self.late += 1
                continue
            if off > self.exp_off:
                self.lost_bytes += off - self.exp_off
                self.lost_dgrams += max(1, (seq - self.exp_seq) & 0xFFFFFFFF)
                self.parser.reset()
                self.synced = False
            self.exp_off = off + dlen
            self.exp_seq = (seq + 1) & 0xFFFFFFFF
            if self.synced:
                out.extend(self.parser.feed(mv[DG_HDR:n]))
            elif first != DG_NONE:
                self.synced = True
                out.extend(self.parser.feed(mv[DG_HDR + first:n]))
        self.sock.setblocking(True)
        return out


# ------------------------------------------------------------------------------------
def _test(ip, with_ad):
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("  OK   " if cond else "  ERR  ") + msg)
        ok &= bool(cond)

    sdr = LibreSDR(ip)
    inf = sdr.info()
    print("INFO:", inf)
    check(inf["proto"] == 3, "protocollo versione 3")

    for size in (0, 1, 100, 1460):
        d = os.urandom(size)
        check(sdr.ping(d) == d, "ping con eco di %d byte" % size)

    for addr, (name, magic) in BLOCK_IDS.items():
        v = sdr.rd(addr)
        check(v == magic, "ID %s a 0x%05x = 0x%08x" % (name, addr, v))

    for v in (0xA5A55A5A, 0x12345678, 0):
        sdr.wr(REG_SCRATCH, v)
        check(sdr.rd(REG_SCRATCH) == v, "scratch scritto e riletto 0x%08x" % v)

    w = sdr.rd_block(0x0000, 4)
    check(w[0] == 0x4C534452, "lettura di 4 parole consecutive da 0x0000")

    for bad, what in ((lambda: sdr.rd(0x80000), "indirizzo fuori finestra"),
                      (lambda: sdr.rd(0x2), "indirizzo non allineato"),
                      (lambda: sdr.call(0x7F), "comando sconosciuto")):
        try:
            bad()
            check(False, what + " accettato")
        except LsdrError as e:
            check(True, what + " rifiutato: " + str(e))

    # memoria di uscita FFT: 64 KB a blocchi, misura della velocita'
    t = time.perf_counter()
    reps = 8
    for _ in range(reps):
        data = sdr.rd_block(0x40000, 16384)
    dt = time.perf_counter() - t
    check(len(data) == 16384, "lettura 64 KB della memoria FFT x%d: %.2f MB/s" % (reps, reps * 65536 / dt / 1e6))

    # ritrasmissione: la stessa richiesta (stesso seq) viene servita dalla risposta memorizzata
    st0 = sdr.stats()
    sdr.seq = (sdr.seq + 1) & 0xFF
    req = struct.pack("<HBBII", MAGIC, CMD_WR, sdr.seq, REG_SCRATCH, 1) + struct.pack("<I", 0x0BADF00D)
    rsps = []
    for _ in range(3):
        sdr.sock.sendto(req, sdr.addr)
        sdr.sock.settimeout(1.0)
        rsps.append(sdr.sock.recvfrom(2048)[0])
    st1 = sdr.stats()
    check(rsps[0] == rsps[1] == rsps[2], "risposte identiche alle ritrasmissioni")
    check(st1["duplicates"] - st0["duplicates"] == 2 and st1["requests"] - st0["requests"] == 2,
          "ritrasmissioni non rieseguite (eseguite %d, duplicati %d)" %
          (st1["requests"] - st0["requests"] - 1, st1["duplicates"] - st0["duplicates"]))
    check(sdr.rd(REG_SCRATCH) == 0x0BADF00D, "scrittura eseguita una volta")
    sdr.wr(REG_SCRATCH, 0)
    print("statistiche firmware:", sdr.stats())

    if with_ad:
        print("AD9363: init (qualche secondo)...")
        t = time.perf_counter()
        sdr.ad_init()
        print("  init in %.1f s" % (time.perf_counter() - t))
        sdr.set_rate(30_720_000)
        sdr.tune(tx=False)
        print("  taratura LVDS RX fatta (mappa in console)")
        try:
            sdr.set_rx_lo(100_000_000)
            check(False, "LO RX 100 MHz accettato in modo AD9363 (gamma 325-3800 MHz)")
        except LsdrError as e:
            check(e.status == 6, "LO RX 100 MHz fuori gamma rifiutato: " + str(e))
        sdr.set_rx_lo(433_920_000)
        sdr.set_tx_lo(1_000_000_000)
        sdr.set_rx_gain(0, 30)
        st = sdr.ad_status()
        print("  stato:", st)
        check(st["ready"] == 1, "AD9363 pronto")
        check(abs(st["rx_lo_hz"] - 433_920_000) < 1000, "LO RX 433,92 MHz (letto %d Hz)" % st["rx_lo_hz"])
        check(abs(st["tx_lo_hz"] - 1_000_000_000) < 1000, "LO TX 1 GHz (letto %d Hz)" % st["tx_lo_hz"])
        check(abs(st["rx_fs_hz"] - 30_720_000) < 10, "sample rate 30,72 MS/s")
        check(sdr.ad_spi_read(0x037) & 0xF8 == 0x08, "ID prodotto AD9363 via SPI")

    print("ritrasmissioni fatte dalla libreria: %d" % sdr.retransmits)
    print("ESITO:", "OK" if ok else "FALLITO")
    return ok


def stream_test(ip, seconds=2.0, fmt=IQ_8, src=SRC_RX1, log2w=10, trace_decim=0):
    """Misura lo streaming su UDP: banda, datagrammi persi in rete, pacchetti persi nel PL, continuita'."""
    sdr = LibreSDR(ip)
    st = sdr.ad_status()
    if not st["ready"]:
        print("AD9363 non inizializzato: init, rate 30,72 MS/s, taratura LVDS...")
        sdr.ad_init()
        sdr.set_rate(30_720_000)
        sdr.tune()
        st = sdr.ad_status()
    fs = st["rx_fs_hz"]
    shift = {IQ_8: 16, IQ_16: 11, IQ_32: 0, IQ_12: 11}[fmt]       # sorgenti grezze: 12 bit x 2048
    bpp = {IQ_8: 2, IQ_16: 4, IQ_32: 8, IQ_12: 3}[fmt]
    print("sorgente %d, formato %d bit, fs %.2f MS/s: flusso atteso %.1f MB/s (+ intestazioni)" %
          (src, {IQ_8: 8, IQ_16: 16, IQ_32: 32, IQ_12: 12}[fmt], fs / 1e6, fs * bpp / 1e6 if src in (1, 2) else float("nan")))
    rx = StreamRx(trace_decim=max(1, trace_decim), decode=False)
    print("ricezione sulla porta UDP %d, buffer di sistema %d MB" % (rx.port, rx.rcvbuf >> 20))
    sdr.stream_start(rx.port, src=src, fmt=fmt, shift=shift, log2w=log2w, trace_decim=trace_decim)
    t0 = time.perf_counter()
    first_t = None
    b0 = 0
    while time.perf_counter() - t0 < seconds:
        rx.poll(0.05)
        if first_t is None and rx.dgrams:
            first_t, b0 = time.perf_counter(), rx.net_bytes
    t1 = time.perf_counter()
    sdr.stream_stop()
    rx.poll(0.2)
    stat = sdr.stream_status()
    par = rx.parser
    dt = t1 - (first_t or t0)
    mbs = (rx.net_bytes - b0) / dt / 1e6 if dt > 0 else 0
    print("ricevuti %.1f MB in %.2f s: %.1f MB/s, datagrammi %d (persi in rete o sul PC %d, %d byte, in ritardo %d)" %
          (rx.net_bytes / 1e6, dt, mbs, rx.dgrams, rx.lost_dgrams, rx.lost_bytes, rx.late))
    print("pacchetti PL: I/Q %d (persi nel PL %d), tracce %d (perse %d), errori di sequenza %d, di continuita' %d" %
          (par.n_iq, par.lost_iq, par.n_tr, par.lost_tr, par.seq_err, par.gap_err))
    print("scheda:", stat)
    sdr.close()
    rx.close()
    ok = rx.lost_dgrams == 0 and par.seq_err == 0 and par.gap_err == 0 and par.lost_iq == 0 and par.lost_tr == 0
    print("ESITO:", "OK (nessuna perdita)" if ok else "PERDITE (vedi sopra: in rete/PC o nel PL)")
    return ok


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "stream":
        a = sys.argv[2:]
        secs = float(a[0]) if len(a) > 0 else 2.0
        fmt = {"8": IQ_8, "16": IQ_16, "32": IQ_32, "12": IQ_12}[a[1]] if len(a) > 1 else IQ_8
        src = int(a[2]) if len(a) > 2 else SRC_RX1
        l2w = int(a[3]) if len(a) > 3 else 10
        trd = int(a[4]) if len(a) > 4 else 0
        ip = a[5] if len(a) > 5 else "192.168.50.2"
        sys.exit(0 if stream_test(ip, secs, fmt, src, l2w, trd) else 1)
    if len(sys.argv) >= 2 and sys.argv[1] == "map":
        sdr = LibreSDR(sys.argv[2] if len(sys.argv) > 2 else "192.168.50.2")
        inf = sdr.info()
        print("firmware %s, PL %s" % (inf["fw"], inf["pl_version"]))
        m = sdr.pl_map()
        if not m:
            print("mappa dei blocchi non disponibile (serve firmware >= 0.15 e PL lsdr_base >= 0.4)")
        for e in m:
            if e["kind"] == "registri":
                print("  0x%05x  %s  registri  v%-3d caps 0x%08x" % (e["offset"], e["tag"], e["version"], e["caps"]))
            else:
                print("  0x%05x  %s  memoria   %d KB" % (e["offset"], e["tag"], e["size"] >> 10))
        sys.exit(0)
    if len(sys.argv) >= 2 and sys.argv[1] in ("test", "test-ad"):
        ip = sys.argv[2] if len(sys.argv) > 2 else "192.168.50.2"
        sys.exit(0 if _test(ip, sys.argv[1] == "test-ad") else 1)
    print(__doc__)
