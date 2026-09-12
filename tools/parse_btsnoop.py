"""Parse an Android btsnoop HCI log and extract ATT write traffic (BLE)."""
import struct
import sys

ATT_NAMES = {
    0x01: "ERROR_RSP", 0x02: "MTU_REQ", 0x03: "MTU_RSP", 0x04: "FIND_INFO_REQ",
    0x05: "FIND_INFO_RSP", 0x08: "READ_BY_TYPE_REQ", 0x09: "READ_BY_TYPE_RSP",
    0x0A: "READ_REQ", 0x0B: "READ_RSP", 0x10: "READ_BY_GRP_TYPE_REQ",
    0x11: "READ_BY_GRP_TYPE_RSP", 0x12: "WRITE_REQ", 0x13: "WRITE_RSP",
    0x16: "PREPARE_WRITE_REQ", 0x17: "PREPARE_WRITE_RSP", 0x18: "EXEC_WRITE_REQ",
    0x1B: "NOTIFY", 0x1D: "INDICATE", 0x1E: "CONFIRM", 0x52: "WRITE_CMD",
}


def parse(path):
    data = open(path, "rb").read()
    if data[:8] != b"btsnoop\x00":
        raise SystemExit("not a btsnoop file")
    version, datalink = struct.unpack(">II", data[8:16])
    off = 16
    recs = []
    while off + 24 <= len(data):
        orig_len, incl_len, flags, drops, ts = struct.unpack(">IIIIq", data[off:off + 24])
        off += 24
        if incl_len > len(data) - off:
            break
        pkt = data[off:off + incl_len]
        off += incl_len
        recs.append((flags, pkt))
    return datalink, recs


def hexs(b):
    return " ".join("%02x" % x for x in b)


def main(path, mode="all"):
    datalink, recs = parse(path)
    print("# datalink=%d records=%d" % (datalink, len(recs)))
    acl_buf = {}
    for i, (flags, pkt) in enumerate(recs):
        if not pkt:
            continue
        h4 = pkt[0]
        body = pkt[1:]
        if h4 == 0x01:
            if len(body) >= 3:
                op = struct.unpack("<H", body[:2])[0]
                if mode in ("all", "cmd"):
                    print("[%04d] CMD  op=0x%04x len=%d  %s" % (i, op, body[2], hexs(body[:64])))
        elif h4 == 0x04:
            if len(body) >= 2:
                ev = body[0]
                if mode in ("all", "evt"):
                    print("[%04d] EVT  0x%02x %s" % (i, ev, hexs(body[:48])))
        elif h4 == 0x02:
            if len(body) < 4:
                continue
            handle_flags, dlen = struct.unpack("<HH", body[:4])
            handle = handle_flags & 0x0FFF
            pb = (handle_flags >> 12) & 0x3
            payload = body[4:4 + dlen]
            buf = acl_buf.setdefault(handle, bytearray())
            buf += payload
            if pb in (0x0, 0x2) and len(payload) > 0:
                # start/complete L2CAP frame
                for rec in extract_l2cap(bytes(buf), handle):
                    print("[%04d] %s" % (i, rec))
                acl_buf[handle] = bytearray()
            elif pb == 0x1:
                # continuation of a prior reassembled unit: emit att directly
                for rec in extract_l2cap(bytes(buf), handle, reassembled=True):
                    print("[%04d] %s" % (i, rec))
                acl_buf[handle] = bytearray()


def extract_l2cap(frame, handle, reassembled=False):
    out = []
    if len(frame) < 4:
        return out
    l2len, cid = struct.unpack("<HH", frame[:4])
    att = frame[4:4 + l2len]
    if cid not in (0x0004, 0x0005) or not att:
        return out
    op = att[0]
    name = ATT_NAMES.get(op, "OP_%02x" % op)
    if op in (0x52, 0x12, 0x16):
        h = struct.unpack("<H", att[1:3])[0]
        val = att[3:]
        out.append("ATT %-16s handle=0x%04x len=%d HEX=%s" % (name, h, len(val), hexs(val)))
        try:
            txt = val.decode("ascii")
            if all(32 <= ord(c) < 127 or c in "\r\n\t" for c in txt):
                out.append("    TXT %r" % txt)
        except Exception:
            pass
    elif op in (0x1B, 0x1D):
        h = struct.unpack("<H", att[1:3])[0]
        out.append("ATT %-16s handle=0x%04x HEX=%s" % (name, h, hexs(att[3:])))
    elif op == 0x0B:
        out.append("ATT READ_RSP HEX=%s" % hexs(att[1:]))
    elif op in (0x09, 0x11):
        out.append("ATT %-16s %s" % (name, hexs(att[1:])))
    elif op == 0x03:
        out.append("ATT MTU_RSP %s" % hexs(att[1:]))
    else:
        out.append("ATT %-16s %s" % (name, hexs(att[1:20])))
    return out


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "all")
