"""Extract RFCOMM (SPP) data payloads from an Android btsnoop HCI log."""
import struct
import sys
from parse_btsnoop import parse, hexs

MCC_TYPES = {0x20: "PN", 0x24: "MSC", 0x04: "RPN", 0x14: "RLS", 0x08: "FCon",
             0x28: "FCoff", 0xE0: "NSC", 0x38: "TEST"}


def reassemble(path):
    """Yield (idx, handle, l2cid, l2payload) reassembled L2CAP frames."""
    _, recs = parse(path)
    bufs = {}
    for i, (f, p) in enumerate(recs):
        if not p or p[0] != 0x02:
            continue
        b = p[1:]
        if len(b) < 4:
            continue
        hf, dlen = struct.unpack("<HH", b[:4])
        handle = hf & 0xFFF
        pb = (hf >> 12) & 0x3
        payload = b[4:4 + dlen]
        if pb in (0x0, 0x2):
            bufs[handle] = bytearray(payload)
        elif pb == 0x1:
            bufs.setdefault(handle, bytearray()).extend(payload)
        else:
            bufs[handle] = bytearray(payload)
        data = bytes(bufs.get(handle, b""))
        if len(data) >= 4:
            l2len, cid = struct.unpack("<HH", data[:4])
            if len(data) >= 4 + l2len:
                yield i, handle, cid, data[4:4 + l2len]
                bufs[handle] = bytearray()


def rfcomm_frames(l2payload):
    """Split an RFCOMM stream chunk into frames (best effort)."""
    out = []
    o = 0
    n = len(l2payload)
    while o + 4 <= n:
        addr = l2payload[o]
        ctrl = l2payload[o + 1]
        li = l2payload[o + 2]
        if not (li & 1):
            if o + 5 > n:
                break
            length = (li >> 1) | (l2payload[o + 3] << 7)
            hdr = 4
        else:
            length = li >> 1
            hdr = 3
        start = o + hdr
        if start + length > n:
            break
        info = l2payload[start:start + length]
        out.append((addr, ctrl, info))
        o = start + length
    return out


def main(path):
    for i, handle, cid, payload in reassemble(path):
        if cid == 0x0001:
            continue
        frames = rfcomm_frames(payload)
        for addr, ctrl, info in frames:
            dlci = addr >> 2
            if dlci == 0:
                if info:
                    t = (info[0] >> 2) & 0x3F
                    name = MCC_TYPES.get(t, "MCC_%02x" % info[0])
                    print("[%05d] MCC %-6s %s" % (i, name, hexs(info)))
            else:
                print("[%05d] RFCOMM-UIH dlci=%d len=%d" % (i, dlci, len(info)))
                print("        HEX %s" % hexs(info))
                try:
                    t = info.decode("ascii")
                    if all(32 <= ord(c) < 127 or c in "\r\n\t" for c in t):
                        print("        TXT %r" % t)
                except Exception:
                    pass


if __name__ == "__main__":
    main(sys.argv[1])
