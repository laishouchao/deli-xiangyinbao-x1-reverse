"""得力「相印宝 X1」跨平台蓝牙打印脚本（Python / bleak）。

协议来源（三个开源项目逆向结论合并，均经真机验证）：
  - github.com/laishouchao/deli-xiangyinbao-x1-reverse   (ISSC 通道 + 抓包验证)
  - github.com/dnegrisolli/deli-xiangYinBao-x1-printer  (HELLO 魔数 = CRC32, 初值 0x355B2E21)
  - github.com/yhn666/xiangyinbao-x1-tool               (HPRT ff00 通道 + 浓度/状态位)

帧格式:  02 | cmd | seq | len(LE16) | payload | crc32(LE) | 03
  - CRC32 = zlib.crc32(payload)（HELLO 帧 = zlib.crc32(payload, 0x355B2E21)）
  - seq 从 1 开始每帧 +1（HELLO 帧 seq=0）
位图:    384 点宽 = 48 字节/行, MSB 在前, 1=黑
应答:    真应答 cmd = 请求 cmd+1, 随后紧跟一帧请求回显
打印:    HELLO -> [查询] -> START_PRINT(0x0C,00) -> BITMAP(0x00,<=30行/帧) -> FEED(0x1A, le16(240))

BLE 通道自动探测（本机固件两套都暴露）：
  1) ISSC  49535343-fe7d-4ae5-8fa9-9fafd205e455, 写 8841, 通知 1e4d   <- 优先
  2) HPRT  0000ff00-...,                        写 ff02, 通知 ff01
关键坑：必须用 Write Request（response=True），用 writeNoResponse 位图会被静默丢弃。

用法:
  python xyb.py scan
  python xyb.py query [--addr 00:15:83:XX:XX:XX]
  python xyb.py text "A-01" "内容" [--qr URL] [--addr ...]
  python xyb.py image label.png [--addr ...]
  python xyb.py preview out.png "A-01" "内容" [--qr URL]
依赖:  pip install bleak pillow segno
"""
from __future__ import annotations

import argparse
import asyncio
import struct
import sys
import time
import zlib
from pathlib import Path

from bleak import BleakClient, BleakScanner

# ---------------- 通道 UUID ----------------

ISSC_SERVICE = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
ISSC_WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
ISSC_NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"

HPRT_SERVICE = "0000ff00-0000-1000-8000-00805f9b34fb"
HPRT_WRITE = "0000ff02-0000-1000-8000-00805f9b34fb"
HPRT_NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"

NAME_HINTS = ("xiangyinbao", "x1", "xyb")

# ---------------- 协议常量 ----------------

WIDTH_DOTS = 384
WIDTH_BYTES = 48
ROWS_PER_BAND = 30          # 官方分带上限，打不全可调小到 16/12
HELLO_CRC_KEY = 0x35769521  # HELLO 帧 CRC 初值（实测反解：zlib.crc32(payload, 0x35769521) = 0x2144DF1C，
                            # 与 yhn666 仓库的"默认密钥"结论一致；dnegrisolli 的 0x355B2E21 是错的）
FEED_DOTS = 240             # 打印结束走纸 240 点 ≈ 30mm（官方固定值）

CMD_BITMAP = 0x00
CMD_STATUS = 0x04
CMD_GET_NAME = 0x06
CMD_GET_SN = 0x0A
CMD_START_PRINT = 0x0C
CMD_GET_BATTERY = 0x10
CMD_FEED = 0x1A
CMD_GET_INFO = 0x1F
CMD_HELLO = 0x18

STATUS_BITS = {0x01: "缺纸", 0x02: "打印头过热", 0x04: "电量低", 0x08: "开盖", 0x10: "电池异常"}


def crc32(data: bytes, init: int = 0) -> int:
    return zlib.crc32(data, init) & 0xFFFFFFFF


def frame(cmd: int, seq: int, payload: bytes, hello: bool = False) -> bytes:
    init = HELLO_CRC_KEY if hello else 0
    return (bytes([0x02, cmd & 0xFF, seq & 0x7F]) + struct.pack("<H", len(payload))
            + payload + struct.pack("<I", crc32(payload, init)) + b"\x03")


HELLO_FRAME = frame(CMD_HELLO, 0, b"\x21\x95\x76\x35", hello=True)
# = 02 18 00 04 00 21 95 76 35 1C DF 44 21 03（与官方 App 抓包逐字节一致）


def pack_bitmap(pixels: bytes, w: int, h: int) -> bytes:
    """灰度/RGB 原始像素 -> 1bpp（1=黑），阈值 128。也可直接传已打包的 1bpp 数据。"""
    raise NotImplementedError  # 由 render 层实现


class X1Printer:
    """X1 蓝牙打印会话。用法:

    async with X1Printer(addr) as p:
        await p.handshake()
        info = await p.query_all()
        await p.print_bitmap(bitmap_bytes, rows)
    """

    def __init__(self, addr: str | None = None, band_rows: int = ROWS_PER_BAND):
        self.addr = addr
        self.band_rows = band_rows
        self.client: BleakClient | None = None
        self.write_uuid = None
        self.notify_uuid = None
        self.channel = None
        self.rx = bytearray()
        self.seq = 0
        self._resp_q: asyncio.Queue = asyncio.Queue()
        self._notify_task = None

    # ---------- 连接与通道探测 ----------

    async def __aenter__(self):
        return await self.connect()

    async def __aexit__(self, *_):
        await self.disconnect()

    async def connect(self):
        if not self.addr:
            self.addr = await self._auto_discover()
            if not self.addr:
                raise RuntimeError("未发现相印宝 X1：请确认开机、App 已断开、距离 <1m")
        self.client = BleakClient(self.addr, timeout=15)
        await self.client.connect()
        await self._pick_channel()
        await self.client.start_notify(self.notify_uuid, self._on_notify)
        await asyncio.sleep(0.5)  # 订阅后稳定延时，实测立发会丢通知
        self._notify_task = asyncio.create_task(self._reader())
        return self

    async def _auto_discover(self) -> str | None:
        devs = await BleakScanner.discover(timeout=12.0, return_adv=True)
        best, best_rssi = None, -999
        for a, (d, adv) in devs.items():
            name = (adv.local_name or d.name or "")
            if "xiangyinbao" in name.lower() or a.upper().startswith("00:15:83"):
                if (adv.rssi or -999) > best_rssi:
                    best, best_rssi = a, adv.rssi
        return best

    async def _pick_channel(self):
        svcs = {s.uuid: s for s in self.client.services}
        # 实测结论：ISSC 通道在多次会话后 HELLO 会卡死（ack 03 且逐渐无响应），
        # HPRT(ff00) 通道每次都是全新会话（ack 00），故 HPRT 优先。
        if HPRT_SERVICE in svcs:
            self.channel = "HPRT"
            self.write_uuid, self.notify_uuid = HPRT_WRITE, HPRT_NOTIFY
        elif ISSC_SERVICE in svcs:
            self.channel = "ISSC"
            self.write_uuid, self.notify_uuid = ISSC_WRITE, ISSC_NOTIFY
        else:
            raise RuntimeError(f"未找到透传服务，实际服务: {list(svcs)}")
        print(f"[channel] {self.channel}  write={self.write_uuid} notify={self.notify_uuid}")

    async def disconnect(self):
        if self._notify_task:
            self._notify_task.cancel()
        if self.client and self.client.is_connected:
            await self.client.disconnect()

    # ---------- 收发 ----------

    async def _on_notify(self, _ch, data: bytearray):
        self.rx.extend(data)

    async def _reader(self):
        """从 rx 缓冲里切完整帧入队。"""
        while True:
            await asyncio.sleep(0.01)
            while True:
                f = self._pop_frame()
                if f is None:
                    break
                self._resp_q.put_nowait(f)

    def _pop_frame(self):
        buf = self.rx
        i = 0
        while i + 10 <= len(buf):
            if buf[i] != 0x02:
                i += 1
                continue
            ln = buf[i + 3] | (buf[i + 4] << 8)
            end = i + 5 + ln + 5
            if ln > 4096 or end > len(buf) or buf[end - 1] != 0x03:
                i += 1
                continue
            payload = bytes(buf[i + 5:i + 5 + ln])
            cmd, seq = buf[i + 1], buf[i + 2]
            del buf[:end]
            return {"cmd": cmd, "seq": seq, "payload": payload}
        return None

    async def send(self, data: bytes):
        """按 MTU 分块，强制 Write Request（response=True，关键！）。"""
        n = max(20, self.client.mtu_size - 3)
        for i in range(0, len(data), n):
            await self.client.write_gatt_char(self.write_uuid, data[i:i + n], response=True)
            await asyncio.sleep(0.02)

    async def request(self, cmd: int, payload: bytes, timeout=3.0):
        """发送请求帧并等待真应答（cmd+1）。回显帧会被丢弃。"""
        self.seq = (self.seq + 1) & 0x7F
        await self.send(frame(cmd, self.seq, payload))
        deadline = time.monotonic() + timeout
        echo_seen = False
        while time.monotonic() < deadline:
            try:
                f = await asyncio.wait_for(self._resp_q.get(), timeout=max(0.05, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                break
            if f["cmd"] == cmd:
                echo_seen = True
                continue
            if f["cmd"] == cmd + 1:
                return f["payload"]
        if not echo_seen:
            raise TimeoutError(f"cmd 0x{cmd:02X} 无应答")
        return None  # 只收到回显

    # ---------- 高层操作 ----------

    async def handshake(self):
        """HELLO 固定帧（seq=0）。

        实测设备应答载荷可能是 00（首次连接）或 03（重复连接/会话仍在），
        两者都不影响后续指令，因此不校验载荷，链路活性由 query 里的 GET_NAME 验证。
        """
        await self.send(HELLO_FRAME)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                f = await asyncio.wait_for(self._resp_q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                break
            if f["cmd"] == CMD_HELLO:
                print(f"[hello] ack={f['payload'].hex()}（00=新会话，03=复用会话，均可继续）")
                return True
        # HELLO 无应答不直接失败：部分固件对重复 HELLO 保持沉默，
        # 但查询指令仍正常。用 GET_NAME 验证链路活性。
        print("[hello] 无应答，尝试直接查询验证链路…")
        try:
            name = await self.request(CMD_GET_NAME, b"\x00")
            if name:
                return True
        except TimeoutError:
            pass
        raise TimeoutError("握手失败：设备无应答（检查是否被手机 App 占用 / 是否休眠）")

    async def query_all(self) -> dict:
        info = {}
        for key, cmd in (("name", CMD_GET_NAME), ("battery", CMD_GET_BATTERY),
                         ("sn", CMD_GET_SN), ("status", CMD_STATUS), ("info", CMD_GET_INFO)):
            try:
                r = await self.request(cmd, b"\x00")
            except TimeoutError:
                r = None
            info[key] = r
        return info

    async def print_bitmap(self, bitmap: bytes, rows: int, feed_dots: int = FEED_DOTS):
        """完整打印一页：START_PRINT -> 位图带(<=30行) -> FEED。"""
        assert len(bitmap) == rows * WIDTH_BYTES, "位图必须是 48 字节/行"
        r = await self.request(CMD_START_PRINT, b"\x00")
        if r is not None:
            print(f"[start] ack={r.hex()}")
        band = self.band_rows * WIDTH_BYTES
        n_bands = (rows * WIDTH_BYTES + band - 1) // band
        for i in range(n_bands):
            chunk = bitmap[i * band:(i + 1) * band]
            self.seq = (self.seq + 1) & 0x7F
            await self.send(frame(CMD_BITMAP, self.seq, chunk))  # BITMAP 无应答，不要等
        feed = struct.pack("<H", feed_dots)
        r = await self.request(CMD_FEED, feed)
        if r is not None:
            print(f"[feed] ack={r.hex()}")


# ---------------- 标签渲染 ----------------

def render_label(lines: list[str], qr_data: str | None = None,
                 font_size: int = 32, margin: int = 12):
    """渲染 384px 宽 1bpp 标签 -> (bitmap, rows)。"""
    from PIL import Image, ImageDraw, ImageFont

    def load_font(size):
        for cand in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf",
                     "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
                     "/System/Library/Fonts/PingFang.ttc"):
            try:
                return ImageFont.truetype(cand, size)
            except Exception:
                continue
        return ImageFont.load_default()

    blocks = []
    font = load_font(font_size)
    line_h = int(font_size * 1.35)
    max_w = WIDTH_DOTS - margin * 2
    text_lines = []
    for raw in lines:
        while raw and font.getlength(raw) > max_w:
            cut = len(raw)
            while cut > 1 and font.getlength(raw[:cut]) > max_w:
                cut -= 1
            text_lines.append(raw[:cut])
            raw = raw[cut:]
        text_lines.append(raw)
    h = max(1, line_h * len(text_lines)) + margin * 2
    img = Image.new("L", (WIDTH_DOTS, h), 255)
    d = ImageDraw.Draw(img)
    y = margin
    for line in text_lines:
        d.text((margin, y), line, font=font, fill=0)
        y += line_h
    blocks.append(img)

    if qr_data:
        try:
            import segno
        except ImportError:
            print("提示: pip install segno 后才能打二维码，本次跳过 QR")
            qr_data = None
    if qr_data:
        qr = segno.make(qr_data, error="m")
        size = 200
        qimg = qr.to_pil(scale=8, border=2).convert("L").resize((size, size), Image.Resampling.NEAREST)
        canvas = Image.new("L", (WIDTH_DOTS, size + 10), 255)
        canvas.paste(qimg, ((WIDTH_DOTS - size) // 2, 4))
        blocks.append(canvas)

    total_h = sum(b.height for b in blocks) + 14 * (len(blocks) - 1)
    page = Image.new("L", (WIDTH_DOTS, total_h), 255)
    y = 0
    for b in blocks:
        page.paste(b, (0, y))
        y += b.height + 14
    return image_to_bitmap(page)


def image_to_bitmap(img) -> tuple[bytes, int]:
    """PIL Image -> 1bpp（1=黑），自动缩放到 384 宽。"""
    from PIL import Image as _Image
    img = img.convert("L")
    if img.width != WIDTH_DOTS:
        nh = max(1, round(img.height * WIDTH_DOTS / img.width))
        img = img.resize((WIDTH_DOTS, nh), _Image.Resampling.LANCZOS)
    px = img.load()
    out = bytearray(WIDTH_BYTES * img.height)
    for y in range(img.height):
        base = y * WIDTH_BYTES
        for x in range(WIDTH_DOTS):
            if px[x, y] < 128:
                out[base + (x >> 3)] |= 0x80 >> (x & 7)
    return bytes(out), img.height


def save_preview(path: str, bitmap: bytes, rows: int):
    from PIL import Image
    # mode "1": 0=黑 1=白，先填白底再画黑点
    img = Image.new("1", (WIDTH_DOTS, rows), 1)
    px = img.load()
    for y in range(rows):
        for x in range(WIDTH_DOTS):
            if bitmap[y * WIDTH_BYTES + (x >> 3)] & (0x80 >> (x & 7)):
                px[x, y] = 0
    img.save(path)


# ---------------- CLI ----------------

async def cmd_scan(_args):
    devs = await BleakScanner.discover(timeout=12.0, return_adv=True)
    hit = False
    for a, (d, adv) in sorted(devs.items(), key=lambda kv: -(kv[1][1].rssi or -999)):
        name = adv.local_name or d.name
        if "xiangyinbao" in (name or "").lower() or a.upper().startswith("00:15:83"):
            print(f"{adv.rssi:>4} {a}  {name}")
            hit = True
    if not hit:
        print("未发现相印宝 X1（确认开机、App 已断开）")


async def cmd_query(args):
    async with X1Printer(args.addr) as p:
        await p.handshake()
        info = await p.query_all()
        name = info["name"]
        print("设备名 :", name.decode(errors="replace") if name else "-")
        print("电量   :", info["battery"][0] if info["battery"] else "-", "%")
        print("序列号 :", info["sn"].decode(errors="replace") if info["sn"] else "-")
        st = info["status"]
        if st:
            flags = [t for bit, t in STATUS_BITS.items() if st[0] & bit]
            print("状态   :", st.hex(), "正常" if not flags else "/".join(flags))
        print("信息   :", info["info"].hex() if info["info"] else "-")


async def cmd_text(args):
    lines = [args.title] + args.lines
    bitmap, rows = render_label(lines, qr_data=args.qr, font_size=args.font)
    if args.preview:
        save_preview(args.preview, bitmap, rows)
        print("预览已保存:", args.preview)
    if args.dry:
        return
    async with X1Printer(args.addr) as p:
        await p.handshake()
        await p.print_bitmap(bitmap, rows)
    print(f"打印完成（{rows} 行）")


async def cmd_image(args):
    from PIL import Image
    bitmap, rows = image_to_bitmap(Image.open(args.path))
    if args.preview:
        save_preview(args.preview, bitmap, rows)
    async with X1Printer(args.addr) as p:
        await p.handshake()
        await p.print_bitmap(bitmap, rows)
    print(f"打印完成（{rows} 行）")


def main():
    ap = argparse.ArgumentParser(description="得力相印宝 X1 蓝牙打印")
    ap.add_argument("--addr", help="打印机 MAC（缺省自动扫描）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan").set_defaults(func=cmd_scan)
    sub.add_parser("query").set_defaults(func=cmd_query)
    sp = sub.add_parser("text")
    sp.add_argument("title")
    sp.add_argument("lines", nargs="*")
    sp.add_argument("--qr")
    sp.add_argument("--font", type=int, default=32)
    sp.add_argument("--preview", help="保存位图 PNG 预览")
    sp.add_argument("--dry", action="store_true", help="只渲染不打印")
    sp.set_defaults(func=cmd_text)
    ip = sub.add_parser("image")
    ip.add_argument("path")
    ip.add_argument("--preview")
    ip.set_defaults(func=cmd_image)
    args = ap.parse_args()
    asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
