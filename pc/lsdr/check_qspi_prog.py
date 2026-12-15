"""Prova di qspi_prog.py contro una flash finta (nessuna scheda)."""
import os, struct, sys, tempfile, zlib
import qspi_prog as Q

class Fake:
    def __init__(s): s.f = bytearray(b"\x5A" * (16 << 20)); s.erased = 0
    def close(s): pass
    def call(s, cmd, addr=0, count=0, payload=b"", **kw):
        if cmd == Q.CMD_INFO: return struct.pack("<3I", 0x010218, 16 << 20, 0)
        if cmd == Q.CMD_ERASE:
            assert struct.unpack("<I", payload)[0] == Q.KEY_ERASE and addr % 0x10000 == 0
            s.f[addr:addr + count] = b"\xFF" * count; s.erased += 1; return b""
        if cmd == Q.CMD_WRITE:
            assert struct.unpack("<I", payload[:4])[0] == Q.KEY_WRITE and count == len(payload) - 4
            for i, b in enumerate(payload[4:]): s.f[addr + i] &= b
            return b""
        if cmd == Q.CMD_READ: return bytes(s.f[addr:addr + count])
        if cmd == Q.CMD_CRC: return struct.pack("<I", zlib.crc32(bytes(s.f[addr:addr + count])) & 0xFFFFFFFF)
        raise AssertionError(cmd)

d = bytearray(os.urandom(300001)); d[0x24:0x28] = b"XNLX"
p = os.path.join(tempfile.mkdtemp(), "BOOT.BIN"); open(p, "wb").write(d)
f = Fake(); Q.write(f, Q.load(p), True)
ok = bytes(f.f[:len(d)]) == bytes(d) and f.erased == 5 and f.f[5 * 0x10000] == 0x5A
f.f[1000] ^= 1
try: Q.verify(f, bytes(d)); ok = False
except SystemExit: pass
print("ESITO:", "TUTTO OK" if ok else "ERRORI"); sys.exit(not ok)
