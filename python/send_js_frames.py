"""把 Node/xyb-protocol.js 组好的 job.bin 逐帧发到真机（纯蓝牙传输层验证）。

job.bin 格式: [len LE16][frame bytes]... 第一帧是 START_PRINT。
握手(HELLO)由 X1Printer.handshake 负责（JS 侧的 HELLO_FRAME 字节已在测试中核对一致）。
"""
import asyncio
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from xyb import X1Printer

ADDR = "00:15:83:1A:7B:02"


def load_frames(path):
    data = Path(path).read_bytes()
    frames, i = [], 0
    while i < len(data):
        ln = data[i] | (data[i + 1] << 8)
        frames.append(bytes(data[i + 2:i + 2 + ln]))
        i += 2 + ln
    return frames


async def main():
    frames = load_frames(Path(__file__).parent.parent / "job.bin")
    print(f"loaded {len(frames)} frames from job.bin")

    async with X1Printer(ADDR) as p:
        await p.handshake()
        for idx, f in enumerate(frames):
            cmd = f[1]
            p.seq = (p.seq + 1) & 0x7F
            if cmd == 0x00:  # BITMAP 无应答
                await p.send(f[:2] + bytes([p.seq]) + f[3:])
                await asyncio.sleep(0.03)
                continue
            # START_PRINT / FEED：等真应答 cmd+1
            await p.send(f[:2] + bytes([p.seq]) + f[3:])
            deadline = time.monotonic() + 3.0
            ack = None
            while time.monotonic() < deadline:
                try:
                    r = await asyncio.wait_for(p._resp_q.get(), timeout=0.4)
                except asyncio.TimeoutError:
                    break
                if r["cmd"] == cmd:
                    continue  # 回显
                if r["cmd"] == cmd + 1:
                    ack = r["payload"]
                    break
            print(f"frame {idx}: cmd=0x{cmd:02X} ack={ack.hex() if ack else '(timeout)'}")
    print("JS 打印链路真机测试完成")


asyncio.run(main())
