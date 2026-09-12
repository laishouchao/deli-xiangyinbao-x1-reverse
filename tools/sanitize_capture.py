"""抓包样本脱敏：把设备唯一标识（序列号）替换成等长占位，并重算该帧 CRC32。

用法:
    python sanitize_capture.py in.bin out.bin "<你的序列号>=00000000000"

替换值必须与原值**等长**（保持帧长不变），脚本会自动重算受影响帧的 CRC32 并自检。
帧格式: 02 CC SS L0 L1 <payload> CRC32(payload,LE) 03
非帧数据（首尾噪声）原样保留。
"""
import struct
import sys
import zlib

START, END = 0x02, 0x03


def walk(buf):
    """遍历字节流，yield (帧起, 帧止, cmd, payload起, payload止)。非帧字节跳过。"""
    i = 0
    n = len(buf)
    while i + 10 <= n:
        if buf[i] != START:
            i += 1
            continue
        ln = struct.unpack("<H", buf[i + 3:i + 5])[0]
        end = i + 10 + ln
        if ln > 8192 or end > n or buf[end - 1] != END:
            i += 1
            continue
        yield i, end, buf[i + 1], i + 5, i + 5 + ln
        i = end


def patch_frame(buf, ps, pe, new_payload):
    """替换某帧 payload 并重算 CRC，返回新帧字节"""
    head = bytes(buf[ps - 5:ps])   # 02 CC SS L0 L1
    crc = struct.pack("<I", zlib.crc32(new_payload) & 0xFFFFFFFF)
    return head + new_payload + crc + bytes([END])


def sanitize(data, subs):
    """subs: [(old:bytes, new:bytes)]，长度必须相同（保持帧长不变）"""
    out = bytearray()
    last = 0
    hits = 0
    for fs, fe, cmd, ps, pe in walk(data):
        out += data[last:fs]
        payload = bytearray(data[ps:pe])
        for old, new in subs:
            if bytes(payload) == old or old in payload:
                payload = payload.replace(old, new)
                hits += 1
        out += patch_frame(data, ps, pe, bytes(payload))
        last = fe
    out += data[last:]
    return bytes(out), hits


def main():
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    src, dst = sys.argv[1], sys.argv[2]
    subs = []
    for spec in sys.argv[3:]:
        old, _, new = spec.partition("=")
        if len(old) != len(new):
            raise SystemExit("占位符长度必须与原值相同: %r -> %r" % (old, new))
        subs.append((old.encode(), new.encode()))

    data = open(src, "rb").read()
    out, hits = sanitize(data, subs)
    open(dst, "wb").write(out)

    # 自检：输出流里每个帧的 CRC 仍应通过，且长度不变
    bad = 0
    for fs, fe, cmd, ps, pe in walk(out):
        want = struct.unpack("<I", out[pe:pe + 4])[0]
        if (zlib.crc32(out[ps:pe]) & 0xFFFFFFFF) != want:
            bad += 1
    print("%s -> %s  (%d 字节, 替换 %d 处, CRC 失败 %d 帧)"
          % (src, dst, len(out), hits, bad))
    if len(out) != len(data):
        raise SystemExit("长度发生变化，帧结构可能被破坏")


if __name__ == "__main__":
    main()
