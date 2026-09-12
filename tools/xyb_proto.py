"""Extract the Deli XiangYinBao (XYB) SPP protocol frames from a btsnoop HCI log.

Frame layout (derived and CRC-verified against real captures):

  HOST -> DEV:  <kind> 0x02 <cmd> <sub> <len LE16> <payload> <crc32 LE>
  DEV  -> HOST: 0x02 <cmd> <sub> <len LE16> <payload> <crc32 LE> 0x03

  * crc32 is zlib.crc32(payload) & 0xffffffff, little-endian  (VERIFIED)
  * <kind> observed as 0x01 (normal) and 0x03 (first request of a session)
"""
import struct
import sys
import zlib
from parse_btsnoop import parse, hexs

CMD_NAMES = {
    0x04: "STATUS?", 0x05: "STATUS",
    0x06: "GET_NAME?", 0x07: "GET_NAME",
    0x0A: "GET_SN?", 0x0B: "GET_SN",
    0x10: "GET_BATTERY?", 0x11: "GET_BATTERY",
    0x18: "HELLO/TOKEN", 0x1F: "GET_INFO?", 0x20: "GET_INFO",
}


def split_rfcomm_data(l2):
    o = 0
    n = len(l2)
    while o + 3 <= n:
        addr = l2[o]
        li = l2[o + 2]
        if li & 1:
            ln = li >> 1
            hdr = 3
        else:
            if o + 4 > n:
                break
            ln = (li >> 1) | (l2[o + 3] << 7)
            hdr = 4
        start = o + hdr
        if start + ln > n:
            break
        if (addr >> 2) != 0:
            yield addr >> 2, l2[start:start + ln]
        o = start + ln


def frames(path, direction=None, decode=True):
    _, recs = parse(path)
    buf = {}
    for i, (f, p) in enumerate(recs):
        if not p or p[0] != 0x02:
            continue
        d = f & 0x01
        b = p[1:]
        if len(b) < 4:
            continue
        hf, dlen = struct.unpack("<HH", b[:4])
        h = hf & 0xFFF
        pb = (hf >> 12) & 0x3
        key = (h, d)
        if pb in (0, 2):
            buf[key] = bytearray(b[4:4 + dlen])
        elif pb == 1:
            buf.setdefault(key, bytearray()).extend(b[4:4 + dlen])
        data = bytes(buf.get(key, b""))
        if len(data) < 4:
            continue
        l2len, cid = struct.unpack("<HH", data[:4])
        if len(data) < 4 + l2len:
            continue
        l2 = data[4:4 + l2len]
        buf[key] = bytearray()
        if cid == 0x0001:
            continue
        for dlci, info in split_rfcomm_data(l2):
            if not info:
                continue
            if direction is not None and d != direction:
                continue
            if decode:
                for rec in decode_frames(info, i, d):
                    yield rec
            else:
                yield (i, d, info)


def decode_frames(info, idx, d):
    o = 0
    while o < len(info):
        if not d:
            # host frame
            if len(info) - o < 9:
                break
            cmd = info[o + 2]
            sub = info[o + 3]
            ln = struct.unpack("<H", info[o + 4:o + 6])[0]
            body = info[o + 6:o + 6 + ln]
            crc = info[o + 6 + ln:o + 10 + ln]
            ok = (struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF) == crc)
            yield ("REQ", idx, info[o], cmd, sub, body, ok)
            o += 10 + ln
        else:
            if len(info) - o < 10:
                break
            cmd = info[o + 1]
            sub = info[o + 2]
            ln = struct.unpack("<H", info[o + 3:o + 5])[0]
            body = info[o + 5:o + 5 + ln]
            crc = info[o + 5 + ln:o + 9 + ln]
            ok = (struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF) == crc)
            yield ("RSP", idx, info[o], cmd, sub, body, ok)
            o += 10 + ln


if __name__ == "__main__":
    path = sys.argv[1]
    only = sys.argv[2] if len(sys.argv) > 2 else None
    for rec in frames(path):
        kind, idx, hdr0, cmd, sub, body, ok = rec
        if only and only not in kind:
            continue
        name = CMD_NAMES.get(cmd, "?")
        print("[%05d] %s kind=0x%02x cmd=0x%02x(%-11s) sub=0x%02x len=%-5d crc=%s" %
              (idx, kind, hdr0, cmd, name, sub, len(body), "OK" if ok else "BAD"))
        if body:
            print("        %s" % hexs(body[:200]))
            try:
                t = body.decode("ascii")
                if all(32 <= ord(c) < 127 or c in "\r\n\t" for c in t):
                    print("        TXT %r" % t)
            except Exception:
                pass
