"""相印包 X1 协议 BLE 实测脚本（PC 端验证用，需 pip install bleak）

用法:
    python xyb_ble.py query [MAC]              # 握手 + 查询设备信息
    python xyb_ble.py print <file.bin> [行数] [MAC]   # 打印抓包里的真实位图（或任意位图）
    python xyb_ble.py test [MAC]               # 打印一张自造的 "M7" 测试图

MAC 也可用环境变量 XYB_ADDR 指定；不传则用 XYB_ADDR。
设备地址每台不同，先用 `python xyb_pc.py scan` 发现。

帧格式: 02 CC SS L0 L1 <payload> CRC32(LE) 03
"""
import asyncio
import os
import struct
import sys
import zlib

ADDR = os.environ.get("XYB_ADDR", "")
SERVICE = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"

CMD = dict(HELLO=0x18, BITMAP=0x00, START_PRINT=0x0C, FLUSH=0x1A,
           GET_NAME=0x06, GET_BATTERY=0x10, GET_SN=0x0A, STATUS=0x04, GET_INFO=0x1F)
HELLO_FRAME = bytes.fromhex("0218000400219576351cdf442103")
WIDTH_BYTES = 48


def frame(cmd, sub, payload=b""):
    p = bytes(payload)
    return (bytes([0x02, cmd, sub & 0xFF]) + struct.pack("<H", len(p)) + p
            + struct.pack("<I", zlib.crc32(p) & 0xFFFFFFFF) + b"\x03")


class Decoder:
    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        out = []
        while len(self.buf) >= 10:
            if self.buf[0] != 0x02:
                self.buf = self.buf[1:]
                continue
            ln = struct.unpack("<H", bytes(self.buf[3:5]))[0]
            if len(self.buf) < 9 + ln + 1:
                break
            payload = bytes(self.buf[5:5 + ln])
            want = struct.unpack("<I", bytes(self.buf[5 + ln:9 + ln]))[0]
            ok = (zlib.crc32(payload) & 0xFFFFFFFF) == want and self.buf[9 + ln] == 0x03
            out.append((self.buf[1], self.buf[2], payload, ok))
            self.buf = self.buf[10 + ln:]
        return out


def build_job(bitmap: bytes, band_rows: int = 24, start_sub: int = 7) -> bytes:
    sub = start_sub - 1
    out = bytearray(frame(CMD["START_PRINT"], (sub := sub + 1) & 0xFF, b"\x00"))
    step = band_rows * WIDTH_BYTES
    for off in range(0, len(bitmap), step):
        out += frame(CMD["BITMAP"], (sub := sub + 1) & 0xFF, bitmap[off:off + step])
    out += frame(CMD["FLUSH"], (sub := sub + 1) & 0xFF, b"\xf0\x00")
    return bytes(out)


async def main():
    global ADDR
    argv = sys.argv[1:]
    mode = argv[0] if argv else "query"
    # 地址来源优先级：--addr MAC > 环境变量 XYB_ADDR > 位置参数里的 MAC
    for i, a in enumerate(argv):
        if a == "--addr" and i + 1 < len(argv):
            ADDR = argv[i + 1]
    if not ADDR:
        for a in argv:
            if a.count(":") == 5:
                ADDR = a
                break
    if not ADDR:
        raise SystemExit(
            "请先指定打印机的蓝牙地址（每台机器不同）：\n"
            "  1) python xyb_pc.py scan          # 扫描并发现地址\n"
            "  2) python xyb_ble.py %s --addr <MAC>\n"
            "     或设置环境变量 XYB_ADDR=<MAC>" % mode)
    print("目标设备:", ADDR)
    dec = Decoder()

    def cb(_s, data):
        d = bytes(data)
        for cmd, sub, payload, ok in dec.feed(d):
            txt = payload.decode("ascii", "replace") if payload[:1].isalpha() else payload.hex(" ")
            print("   <- cmd=0x%02x sub=0x%02x crc=%s %s" % (cmd, sub + 0, "OK " if ok else "BAD", txt))

    from bleak import BleakClient
    async with BleakClient(ADDR, timeout=25) as c:
        print("connected, mtu =", c.mtu_size)
        try:
            await c.start_notify(NOTIFY, cb)
        except Exception as e:
            print("notify failed:", e)

        async def send(data, label):
            print("-> %s  %d bytes" % (label, len(data)))
            n = max(20, c.mtu_size - 3)
            for i in range(0, len(data), n):
                await c.write_gatt_char(WRITE, data[i:i + n], response=True)
                await asyncio.sleep(0.02)

        await send(HELLO_FRAME, "HELLO")
        sub = 0
        for name in ("GET_NAME", "GET_BATTERY", "GET_SN", "STATUS"):
            sub += 1
            await send(frame(CMD[name], sub, b"\x00"), name)
        await asyncio.sleep(1.2)

        if mode == "query":
            return

        if mode == "print":
            path = sys.argv[2]
            # 第 3 个参数是可选的「行数」，传了 MAC 时不要误当行数
            rows = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else 38
            bmp = open(path, "rb").read()
        else:
            rows = 38
            bmp = make_test_bitmap(rows)
        print("bitmap %d bytes (%d rows)" % (len(bmp), rows))
        await send(build_job(bmp), "PRINT JOB")
        await asyncio.sleep(3)
        print("done")


def make_test_bitmap(rows=38):
    """画一个 5x7 点阵放大的 'M7' 测试图"""
    FONT = {
        'M': ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
        '7': ["11111", "00010", "00100", "01000", "01000", "01000", "01000"],
    }
    scale = 2
    bm = bytearray(rows * WIDTH_BYTES)
    text = "M7"
    x0 = 4
    for ch in text:
        g = FONT[ch]
        for r in range(7):
            line = g[r]
            for c in range(5):
                if line[c] != '1':
                    continue
                for dy in range(scale):
                    y = 6 + r * scale + dy
                    for dx in range(scale):
                        x = x0 + (c * scale + dx) * 1
                        if 0 <= x < 384 and 0 <= y < rows:
                            bm[y * WIDTH_BYTES + (x >> 3)] |= 0x80 >> (x & 7)
        x0 += 6 * scale + 2
    return bytes(bm)


asyncio.run(main())
