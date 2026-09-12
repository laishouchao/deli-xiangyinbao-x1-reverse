"""得力「相印包 X1」PC 端打印工具（BLE / SPP 双通道）

依赖:
    pip install bleak pyserial pillow segno

用法:
    python xyb_pc.py scan                       # 扫描并识别打印机
    python xyb_pc.py query                      # 自动连接并查询设备信息
    python xyb_pc.py text "A-01-03" "螺丝 M4"    # 打印文字标签
    python xyb_pc.py label "A-01-03" --qr "https://x/abc" --title "储物箱"
    python xyb_pc.py bin <file.bin> <rows>      # 打印原始位图

通用选项:
    --addr MAC     指定 BLE 地址（默认自动扫描）
    --spp COMx     用经典蓝牙串口（需先在 Windows 配对，会自动列出可用端口）
    --baud 115200  SPP 波特率
    --band 24      每个位图带的行数（打不全就调小）
    --dry          只生成位图不发送（配合 --preview 看效果）
    --preview      把要打印的位图存成 PNG 并打开

协议: 02 CC SS L0 L1 <payload> CRC32(LE) 03，位图 384 点宽 = 48 字节/行，1 = 黑。
"""
import asyncio
import os
import struct
import subprocess
import sys
import time
import zlib

SERVICE = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"

CMD = dict(HELLO=0x18, BITMAP=0x00, START_PRINT=0x0C, FLUSH=0x1A,
           GET_NAME=0x06, GET_BATTERY=0x10, GET_SN=0x0A, STATUS=0x04, GET_INFO=0x1F)
NAMES = {v: k for k, v in CMD.items()}
HELLO_FRAME = bytes.fromhex("0218000400219576351cdf442103")
WIDTH_DOTS = 384
WIDTH_BYTES = 48

NAME_HINTS = ("XIANGYINBAO", "XIANGYIN", "DELI", "X1", "PRINTER")
# X1 用的蓝牙芯片 OUI 前缀，可用来发现同类设备
OUI_HINTS = ("00:15:83",)
# 不写死默认地址：每台打印机地址不同，请用 scan 发现或 --addr 指定
DEFAULT_ADDR = None


def frame(cmd, sub, payload=b""):
    p = bytes(payload)
    return (bytes([0x02, cmd, sub & 0xFF]) + struct.pack("<H", len(p)) + p
            + struct.pack("<I", zlib.crc32(p) & 0xFFFFFFFF) + b"\x03")


class Decoder:
    """从设备回包字节流里切出完整帧"""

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
            if ln > 4096:
                self.buf = self.buf[1:]
                continue
            if len(self.buf) < 10 + ln:
                break
            payload = bytes(self.buf[5:5 + ln])
            want = struct.unpack("<I", bytes(self.buf[5 + ln:9 + ln]))[0]
            ok = (zlib.crc32(payload) & 0xFFFFFFFF) == want and self.buf[9 + ln] == 0x03
            out.append((self.buf[1], self.buf[2], payload, ok))
            del self.buf[:10 + ln]
        return out


def build_job(bitmap, band_rows=24, start_sub=7):
    """一次 START_PRINT + 若干位图带 + 一次 FLUSH = 一张标签"""
    sub = start_sub - 1
    out = bytearray(frame(CMD["START_PRINT"], (sub := sub + 1) & 0xFF, b"\x00"))
    step = band_rows * WIDTH_BYTES
    for off in range(0, len(bitmap), step):
        out += frame(CMD["BITMAP"], (sub := sub + 1) & 0xFF, bitmap[off:off + step])
    out += frame(CMD["FLUSH"], (sub := sub + 1) & 0xFF, b"\xf0\x00")
    return bytes(out)


def build_multi(bitmaps, band_rows=24):
    """多张连打：官方 App 就是一条 START_PRINT 后面跟 N 组 [位图带... + FLUSH]"""
    sub = 6
    out = bytearray(frame(CMD["START_PRINT"], (sub := sub + 1) & 0xFF, b"\x00"))
    step = band_rows * WIDTH_BYTES
    for bmp in bitmaps:
        for off in range(0, len(bmp), step):
            out += frame(CMD["BITMAP"], (sub := sub + 1) & 0xFF, bmp[off:off + step])
        out += frame(CMD["FLUSH"], (sub := sub + 1) & 0xFF, b"\xf0\x00")
    return bytes(out)


def query_frames():
    return b"".join(frame(CMD[k], i + 1, b"\x00")
                    for i, k in enumerate(["GET_NAME", "GET_BATTERY", "GET_SN",
                                           "STATUS", "GET_NAME", "GET_INFO"]))


def describe(cmd, payload):
    """设备回包有两种：cmd = 请求+1 是真正的应答，cmd = 请求 是 ACK/回显"""
    if cmd in NAMES:
        n = NAMES[cmd] + "_ACK"
    elif (cmd - 1) in NAMES:
        n = NAMES[cmd - 1] + "_R"
    else:
        n = "0x%02x" % cmd
    if n.startswith("GET_NAME_R") or (payload[:1].isalpha() and len(payload) > 2):
        return "%-14s %r" % (n, payload.decode("ascii", "replace"))
    if n.startswith("GET_BATTERY_R") and len(payload) >= 1:
        return "%-14s %d%%" % (n, payload[0])
    return "%-14s %s" % (n, payload.hex(" "))


# --------------------------------------------------------------------- 传输层

class BleTransport:
    name = "BLE"

    def __init__(self, addr):
        self.addr = addr
        self.c = None
        self.dec = Decoder()
        self.rx = []

    def _cb(self, _s, data):
        for cmd, sub, payload, ok in self.dec.feed(bytes(data)):
            self.rx.append((cmd, payload))
            print("   <- [%s] %s" % ("OK " if ok else "BAD", describe(cmd, payload)))

    async def open(self):
        from bleak import BleakClient
        self.c = BleakClient(self.addr, timeout=30)
        await self.c.__aenter__()
        print("BLE connected, mtu =", self.c.mtu_size)
        try:
            await self.c.start_notify(NOTIFY, self._cb)
        except Exception as e:
            print("   notify 订阅失败:", e)
        return self

    async def send(self, data, label=""):
        n = max(20, self.c.mtu_size - 3)
        for i in range(0, len(data), n):
            await self.c.write_gatt_char(WRITE, data[i:i + n], response=True)
            await asyncio.sleep(0.02)

    async def close(self):
        try:
            await self.c.__aexit__(None, None, None)
        except Exception:
            pass

    def wait(self, sec):
        return asyncio.sleep(sec)


class SppTransport:
    name = "SPP"

    def __init__(self, port, baud=115200):
        self.port, self.baud = port, baud
        self.s = None
        self.dec = Decoder()

    async def open(self):
        import serial
        self.s = serial.Serial(self.port, self.baud, timeout=0.3)
        print("SPP opened", self.port, self.baud)
        return self

    def _pump(self):
        d = self.s.read(self.s.in_waiting or 1)
        if d:
            for cmd, sub, payload, ok in self.dec.feed(d):
                print("   <- [%s] %s" % ("OK " if ok else "BAD", describe(cmd, payload)))

    async def send(self, data, label=""):
        self.s.write(data)
        self.s.flush()
        await asyncio.sleep(0.02)
        self._pump()

    async def close(self):
        try:
            self.s.close()
        except Exception:
            pass

    async def wait(self, sec):
        end = time.time() + sec
        while time.time() < end:
            self._pump()
            await asyncio.sleep(0.05)


# --------------------------------------------------------------------- 位图渲染

def _font(size):
    from PIL import ImageFont
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf",
              r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simsun.ttc"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_label(lines, qr=None, width=WIDTH_DOTS, pad=8, qr_px=104,
                 font_size=22, line_gap=8, align="left"):
    """渲染标签 -> (bitmap bytes, rows)。返回 1=黑、MSB 在前、48 字节/行。"""
    from PIL import Image, ImageDraw

    qr_img = None
    if qr:
        import segno
        m = segno.make(qr, error="m").matrix
        n = len(m)
        scale = max(1, qr_px // n)
        px = n * scale
        qr_img = Image.new("1", (px, px), 1)
        d = ImageDraw.Draw(qr_img)
        for y in range(n):
            for x in range(n):
                if m[y][x]:
                    d.rectangle([x * scale, y * scale, x * scale + scale - 1,
                                 y * scale + scale - 1], fill=0)
        qr_px = px

    f = _font(font_size)
    d0 = ImageDraw.Draw(Image.new("1", (8, 8)))
    widths, heights = [], []
    for t in lines:
        b = d0.textbbox((0, 0), t, font=f)
        widths.append(b[2] - b[0])
        heights.append(b[3] - b[1])

    x0 = pad + (qr_px + 10 if qr_img else 0)
    avail = width - x0 - pad
    # 太宽就自动缩字号
    while widths and max(widths) > avail and font_size > 10:
        font_size -= 2
        f = _font(font_size)
        d0 = ImageDraw.Draw(Image.new("1", (8, 8)))
        widths, heights = [], []
        for t in lines:
            b = d0.textbbox((0, 0), t, font=f)
            widths.append(b[2] - b[0])
            heights.append(b[3] - b[1])

    text_h = sum(heights) + line_gap * max(0, len(lines) - 1)
    h = max(qr_px if qr_img else 0, text_h) + pad * 2

    img = Image.new("1", (width, h), 1)
    d = ImageDraw.Draw(img)
    if qr_img:
        img.paste(qr_img, (pad, (h - qr_px) // 2))
    y = (h - text_h) // 2
    for i, t in enumerate(lines):
        if align == "center":
            x = x0 + (avail - widths[i]) // 2
        else:
            x = x0
        d.text((x, y - heights[0] + (heights[0] - heights[i])), t, font=f, fill=0)
        y += heights[i] + line_gap

    raw = img.tobytes()          # mode '1'：1 = 白
    rows = len(raw) // WIDTH_BYTES
    bmp = bytes(b ^ 0xFF for b in raw)   # 转成 1 = 黑
    return bmp, rows


def save_preview(bmp, rows, path="preview.png"):
    from PIL import Image
    raw = bytes(b ^ 0xFF for b in bmp)
    im = Image.frombytes("1", (WIDTH_DOTS, rows), raw)
    im = im.resize((WIDTH_DOTS * 2, rows * 2), Image.NEAREST)
    p = os.path.abspath(path)
    im.save(p)
    print("预览已保存:", p)
    try:
        os.startfile(p)
    except Exception:
        pass


# --------------------------------------------------------------------- 主流程

async def find_printer(timeout=15):
    from bleak import BleakScanner
    print("扫描 BLE %ds ..." % timeout)
    devs = await BleakScanner.discover(timeout=timeout)
    hits = [d for d in devs
            if any(h in (d.name or "").upper() for h in NAME_HINTS)
            or any(d.address.upper().startswith(o) for o in OUI_HINTS)]
    for d in hits:
        print("  命中 %s  %s  rssi=%s" % (d.address, d.name,
                                          getattr(d, "rssi", "?")))
    return hits


async def connect(args):
    if args.spp:
        return await SppTransport(args.spp, args.baud).open()
    addr = args.addr or DEFAULT_ADDR
    if not addr:
        hits = await find_printer()
        if not hits:
            print("\n未发现打印机。检查：\n"
                  "  1) 打印机是否开机、电量充足\n"
                  "  2) 手机 App 是否已断开（BLE 被占用时不再广播）\n"
                  "  3) 距离是否 < 1 米\n"
                  "  4) 或用 --addr MAC / --spp COMx 直接指定")
            sys.exit(2)
        addr = hits[0].address
    return await BleTransport(addr).open()


async def run(args):
    if args.cmd == "scan":
        hits = await find_printer(args.timeout)
        if not hits:
            print("未发现打印机")
        return

    if args.cmd == "bin":
        bmp = open(args.cmd_args[0], "rb").read()
        rows = int(args.cmd_args[1]) if len(args.cmd_args) > 1 else len(bmp) // WIDTH_BYTES
    elif args.cmd in ("text", "label"):
        texts = list(args.cmd_args)
        if args.title:
            texts.insert(0, args.title)
        if not texts:
            texts = ["HELLO"]
        bmp, rows = render_label(texts, qr=args.qr, font_size=args.font,
                                 align="center" if args.center else "left")
    else:
        bmp, rows = None, 0

    if bmp:
        print("位图 %d 字节 = %d 行 x 48" % (len(bmp), rows))
        if args.preview:
            save_preview(bmp, rows)
        if args.dry:
            print("(--dry) 不发送")
            return

    t = await connect(args)
    try:
        await t.send(HELLO_FRAME, "HELLO")
        await t.wait(0.4)
        await t.send(query_frames(), "QUERY")
        await t.wait(1.0)
        if args.cmd == "query" or bmp is None:
            return
        job = build_multi([bmp] * args.copies, args.band) if args.copies > 1 \
            else build_job(bmp, args.band)
        await t.send(job, "PRINT JOB")
        await t.wait(3.0 + 1.5 * args.copies)
        print("打印命令已下发（%d 张）" % args.copies)
    finally:
        await t.close()


def main():
    import argparse
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("cmd", nargs="?", default="query",
                    choices=["scan", "query", "text", "label", "bin"])
    ap.add_argument("cmd_args", nargs="*")
    ap.add_argument("--addr")
    ap.add_argument("--spp")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--band", type=int, default=24)
    ap.add_argument("--qr")
    ap.add_argument("--title")
    ap.add_argument("--font", type=int, default=22)
    ap.add_argument("--center", action="store_true")
    ap.add_argument("--copies", type=int, default=1)
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--timeout", type=int, default=15)
    args = ap.parse_args()

    if args.spp and not args.spp.upper().startswith("COM"):
        args.spp = "COM" + args.spp
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
