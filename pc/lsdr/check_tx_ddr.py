"""Prove di tx_ddr.py contro una scheda finta (firmware 0.18 + lsdr_txdma emulati): pacchettizzazione, offset, formato
dei datagrammi, ripetizione dopo una perdita, flusso con controllo di flusso e ritorno del buffer circolare."""
import struct

import numpy as np

import tx_ddr as X

ok_all = True


def chk(name, ok, extra=""):
    global ok_all
    ok_all &= bool(ok)
    print("  [%s] %s %s" % ("OK " if ok else "KO ", name, extra))


class FakeBoard:
    """Emula txnet_input() del firmware e il consumo del PL (CONS avanza di 'rate' byte per chiamata di stato)."""

    def __init__(self, rate=4096, drop_first=0):
        self.mem = bytearray(1 << 22)
        self.regs = {}
        self.pkts = self.bytes = self.bad = self.gaps = self.overflow = 0
        self.expect = None
        self.queued = 0
        self.last_seq = 0
        self.rate = rate
        self.cons = 0
        self.drop = drop_first
        self.addr = ("fake", 0)

    # LibreSDR
    def rd(self, a):
        if a == X.T.TXD + X.DMA_CONS:
            return self.cons
        return self.regs.get(a, 0)

    def wr(self, a, v):
        self.regs[a] = v & 0xFFFFFFFF

    def wr_block(self, a, words):
        for i, w in enumerate(words):
            self.wr(a + 4 * i, w)

    def call(self, cmd, addr=0, count=0, payload=b"", **kw):
        assert cmd == X.CMD_TX_STATUS
        prod = self.regs.get(X.T.TXD + X.DMA_PROD, 0)
        en = self.regs.get(X.T.TXD + X.DMA_CTRL, 0) & 1
        if en:
            self.cons = min(self.cons + self.rate, (self.cons + (prod - self.cons) if (prod - self.cons) > 0 else self.cons)) \
                if (self.regs.get(X.T.TXD + X.DMA_CTRL, 0) >> 1) & 3 == 2 else self.cons
        return struct.pack("<12I", self.pkts, self.bytes, self.bad, self.gaps, self.overflow, self.last_seq, self.queued,
                           prod, self.cons, 1, self.regs.get(X.T.TXD + X.DMA_CTRL, 0), 0)

    # datagrammi
    def dg(self, d):
        if self.drop:
            self.drop -= 1
            return
        magic, typ, _f, seq, off, _r = struct.unpack_from("<HBBIII", d)
        assert magic == X.MAGIC and len(d) <= 1472
        n = len(d) - X.HDR
        body = d[X.HDR:]
        if self.expect is not None and seq != self.expect:
            self.gaps += 1
        self.expect = seq + 1
        self.last_seq = seq
        if typ == X.T_WRITE:
            if n == 0 or n % 4 or off % 4 or off + n > len(self.mem):
                self.bad += 1
                return
            self.mem[off:off + n] = body
        elif typ == X.T_STREAM:
            base_off = self.regs[X.T.TXD + X.DMA_BASE] - X.TXBUF_ADDR
            size = self.regs[X.T.TXD + X.DMA_LEN]
            prod = self.regs.get(X.T.TXD + X.DMA_PROD, 0)
            if n % 8 or (size & (size - 1)) or ((prod - self.cons) & 0xFFFFFFFF) + n > size:
                self.overflow += 1
                return
            pos = self.queued % size
            first = size - pos
            if n <= first:
                self.mem[base_off + pos:base_off + pos + n] = body
            else:
                self.mem[base_off + pos:base_off + size] = body[:first]
                self.mem[base_off:base_off + n - first] = body[first:]
            self.queued = (self.queued + n) & 0xFFFFFFFF
            self.regs[X.T.TXD + X.DMA_PROD] = (prod + n) & 0xFFFFFFFF
        elif typ == X.T_RESET:
            self.queued = 0
            self.regs[X.T.TXD + X.DMA_PROD] = 0
            self.expect = None
            return
        self.pkts += 1
        self.bytes += n


def make(drop=0, rate=4096):
    b = FakeBoard(rate=rate, drop_first=drop)
    t = X.TxDdr(b, send=b.dg)
    return b, t


# patch: niente apply_duc / tx_off su scheda finta
X.T.apply_duc = lambda sdr, cfg, select_adif=True: {"fs_in": cfg.fs_in(), "src": cfg.src}
X.T.tx_off = lambda sdr: None
X.time.sleep = lambda s: None

print("5b: caricamento e riproduzione")
b, t = make()
n = 960
iq = 0.5 * np.exp(2j * np.pi * 100 / 960 * np.arange(n))
r = t.play(iq, loop=True)
exp = X.to_int16(iq).tobytes()
chk("campioni scritti uguali a quelli attesi", bytes(b.mem[:len(exp)]) == exp)
chk("DMA: base, lunghezza e modo ciclico", b.regs[X.T.TXD + X.DMA_BASE] == X.TXBUF_ADDR and b.regs[X.T.TXD + X.DMA_LEN] == len(exp)
    and b.regs[X.T.TXD + X.DMA_CTRL] == 3, "(len %d)" % b.regs[X.T.TXD + X.DMA_LEN])
chk("lunghezza multipla di 128 byte", len(exp) % 128 == 0)
r = t.play(np.ones(100, complex) * 0.1, loop=False)
chk("una volta: riempita a multiplo di 32 campioni", b.regs[X.T.TXD + X.DMA_LEN] % 128 == 0 and r["samples"] == 128, "(%d)" % r["samples"])
print("5b: perdita di un datagramma e ripetizione")
b, t = make(drop=1)
t.play(iq, loop=True)
chk("dopo la perdita il buffer e' completo", bytes(b.mem[:len(exp)]) == exp, "(salti %d)" % b.gaps)
print("5c: flusso")
b, t = make(rate=65536)
t.stream_open(ring_bytes=1 << 16)
rng = np.random.default_rng(1)
sig = (rng.standard_normal(60000) + 1j * rng.standard_normal(60000)) * 0.1
ring = b.mem[:1 << 16]
sent = t.stream_write(sig)
t.stream_flush()
chk("tutti i campioni accettati", sent == len(sig), "(%d)" % sent)
chk("nessun overflow, nessun errore", b.overflow == 0 and b.bad == 0, "(%d, %d)" % (b.overflow, b.bad))
chk("byte accodati = byte inviati", b.queued == (len(sig) * 4) % (1 << 32), "(%d)" % b.queued)
last = X.to_int16(sig).tobytes()[-1024:]
pos = (b.queued - 1024) % (1 << 16)
chk("ultimi byte nel buffer circolare nella posizione giusta", bytes(b.mem[pos:pos + 1024]) == last)
chk("modo flusso avviato", (b.regs[X.T.TXD + X.DMA_CTRL] >> 1) & 3 == 2)
print("ESITO: " + ("TUTTO OK" if ok_all else "CI SONO ERRORI"))
