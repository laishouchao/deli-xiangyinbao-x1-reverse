"""相印包 X1 协议回归测试 —— 不需要打印机，纯本地校验。

    python tests/test_protocol.py

覆盖：
  1. CRC32 与已知值对照
  2. 组帧 -> 解帧 往返零损失
  3. HELLO 帧是固定常量（并断言其校验字段 = CRC32(payload, 密钥 0x35769521)，2026-12 已破解）
  4. 真实抓包 host-print-job.bin 逐帧 CRC 校验
  5. 真实设备应答 device-responses.bin 的帧语义与 CRC
  6. 用真实位图重建打印作业，字节级零损失
"""
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = os.path.join(ROOT, "captures")

START, END = 0x02, 0x03
WIDTH_DOTS, WIDTH_BYTES = 384, 48

CMD = dict(HELLO=0x18, BITMAP=0x00, START_PRINT=0x0C, FLUSH=0x1A,
           GET_NAME=0x06, GET_BATTERY=0x10, GET_SN=0x0A, STATUS=0x04, GET_INFO=0x1F)
NAMES = {v: k for k, v in CMD.items()}
HELLO_FRAME = bytes.fromhex("0218000400219576351cdf442103")
# HELLO 校验字段已破解（2026-12，真机实测反解确认）：
#   zlib.crc32(b"\x21\x95\x76\x35", 0x35769521) == 0x2144DF1C
# 0x35769521 既是 CRC 初值，也是载荷本身（le32）——官方 App 用它提议新密钥 = 0，
# 因此后续所有帧都是标准 CRC32（初值 0）。
HELLO_CRC_KEY = 0x35769521
FLUSH_PAYLOAD = b"\xf0\x00"

fail = 0


def ok(cond, msg):
    global fail
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        fail += 1


def frame(cmd, sub, payload=b""):
    p = bytes(payload)
    return (bytes([START, cmd & 0xFF, sub & 0xFF]) + struct.pack("<H", len(p)) + p
            + struct.pack("<I", zlib.crc32(p) & 0xFFFFFFFF) + bytes([END]))


def parse(buf, key=0):
    """把字节流切成帧，返回 [(cmd, sub, payload, crc_ok)]；key 为 CRC 初值（密钥）"""
    out, i, n = [], 0, len(buf)
    while i + 10 <= n:
        if buf[i] != START:
            i += 1
            continue
        cmd, sub = buf[i + 1], buf[i + 2]
        ln = struct.unpack("<H", buf[i + 3:i + 5])[0]
        end = i + 10 + ln
        if ln > 8192 or end > n or buf[end - 1] != END:
            i += 1
            continue
        pl = buf[i + 5:i + 5 + ln]
        want = struct.unpack("<I", buf[i + 5 + ln:i + 9 + ln])[0]
        out.append((cmd, sub, pl, (zlib.crc32(pl, key) & 0xFFFFFFFF) == want))
        i = end
    return out


# ---------------------------------------------------------------- 1. CRC32
print("1) CRC32 与已知值对照")
for payload, want in [(b"\x00", 0xD202EF8D),
                      (b"\xf0\x00", 0x5565F342),
                      (bytes(384), 0x88BAD147)]:
    got = zlib.crc32(payload) & 0xFFFFFFFF
    ok(got == want, "crc32(%d 字节) = 0x%08X（期望 0x%08X）" % (len(payload), got, want))

# ---------------------------------------------------------------- 2. 往返
print("\n2) 组帧 -> 解帧 往返")
payload = bytes((i * 7 + 3) & 0xFF for i in range(1152))
f = frame(CMD["BITMAP"], 8, payload)
ok(len(f) == 5 + 1152 + 5, "帧长 %d = 5 + 1152 + 5" % len(f))
ok(f[0] == START and f[-1] == END, "首尾字节为 02 / 03")
p = parse(f)
ok(len(p) == 1 and p[0][3], "解帧 CRC 通过")
ok(p[0][0] == CMD["BITMAP"] and p[0][1] == 8, "cmd/sub 还原正确")
ok(p[0][2] == payload, "载荷零损失")

# ---------------------------------------------------------------- 3. HELLO
print("\n3) HELLO 帧：固定常量 + 校验字段 = CRC32(payload, 密钥 0x35769521)")
ok(len(HELLO_FRAME) == 14, "HELLO 帧 14 字节")
hp = HELLO_FRAME[5:9]
in_frame = struct.unpack("<I", HELLO_FRAME[9:13])[0]
ok(in_frame == (zlib.crc32(hp, HELLO_CRC_KEY) & 0xFFFFFFFF),
   "帧内校验 0x%08X == CRC32(payload, 0x35769521)（密钥即载荷 le32 本身）"
   % in_frame)
ok(in_frame != (zlib.crc32(hp) & 0xFFFFFFFF),
   "标准 CRC32（初值 0）不命中 -> 初值必须用密钥 0x35769521")
parsed = parse(HELLO_FRAME, key=HELLO_CRC_KEY)
ok(len(parsed) == 1 and parsed[0][0] == CMD["HELLO"] and parsed[0][3],
   "HELLO 能被正确切出且 CRC 通过（cmd=0x18）")

# ---------------------------------------------------------------- 4. 主机抓包
print("\n4) 真实抓包 host-print-job.bin 逐帧校验")
hp_path = os.path.join(CAP, "host-print-job.bin")
if not os.path.exists(hp_path):
    print("  SKIP  文件不存在")
else:
    buf = open(hp_path, "rb").read()
    frames = parse(buf)

    # HELLO 的校验字段 = CRC32(payload, 0x35769521)（见 3.1 节），单独用密钥校验
    frames_hk = parse(buf, key=HELLO_CRC_KEY)
    hello = [x for x in frames if x[0] == CMD["HELLO"]]
    hello_hk = [x for x in frames_hk if x[0] == CMD["HELLO"]]
    other = [x for x in frames if x[0] != CMD["HELLO"]]
    ok(all(x[3] for x in other),
       "除 HELLO 外 %d/%d 帧 CRC 通过" % (sum(1 for x in other if x[3]), len(other)))
    ok(hello_hk and all(x[3] for x in hello_hk),
       "%d 个 HELLO 帧校验 = CRC32(payload, 0x35769521)（复现 3.1 节结论）" % len(hello_hk))
    ok(hello and not any(x[3] for x in hello),
       "同帧用标准 CRC32（初值 0）校验全部失败（印证密钥必要性）" if hello else "无 HELLO 帧")

    covered = sum(len(x[2]) + 10 for x in frames)
    ok(covered / len(buf) > 0.95, "帧覆盖字节 %.1f%%" % (covered / len(buf) * 100))

    cmds = [x[0] for x in frames]
    ok(cmds[0] == CMD["HELLO"], "首帧是 HELLO")

    starts = [i for i, c in enumerate(cmds) if c == CMD["START_PRINT"]]
    flushes = [i for i, c in enumerate(cmds) if c == CMD["FLUSH"]]
    ok(starts and flushes, "含 START_PRINT(%d) 与 FLUSH(%d)" % (len(starts), len(flushes)))
    ok(all(any(s < f for s in starts) for f in flushes),
       "每个 FLUSH 之前都存在 START_PRINT")

    bm = [x for x in frames if x[0] == CMD["BITMAP"]]
    ok(bm and all(len(x[2]) % WIDTH_BYTES == 0 for x in bm),
       "%d 个位图带，载荷均为 48 的整数倍" % len(bm))
    br = [len(x[2]) // WIDTH_BYTES for x in bm]
    ok(max(br) <= 30, "位图带最大 %d 行（官方每带上限 30 行）" % max(br))

    # 还原官方分带策略：每次 START_PRINT 后紧跟的连续位图带 = 一张标签
    mode, order = {}, []
    for i, c in enumerate(cmds):
        if c != CMD["START_PRINT"]:
            continue
        g, j = [], i + 1
        while j < len(cmds) and cmds[j] == CMD["BITMAP"]:
            g.append(len(frames[j][2]) // WIDTH_BYTES)
            j += 1
        if g:
            key = tuple(g)
            if key not in mode:
                order.append(key)
            mode[key] = mode.get(key, 0) + 1
    ok((30, 8) in mode,
       "观察到官方把 38 行标签切成 30 + 8（出现 %d 次）" % mode.get((30, 8), 0))
    ok((24,) in mode,
       "观察到 24 行单带标签（出现 %d 次）" % mode.get((24,), 0))
    print("         分带模式: %s" % "  ".join(
        "%s x%d" % ("+".join(str(r) for r in k), mode[k]) for k in order))

    # 多张连打：一个 START_PRINT 后跟多组 [位图 + FLUSH]
    grp = 0
    i = 0
    while i < len(cmds):
        if cmds[i] == CMD["START_PRINT"]:
            j, nf = i + 1, 0
            while j < len(cmds) and cmds[j] in (CMD["BITMAP"], CMD["FLUSH"]):
                if cmds[j] == CMD["FLUSH"]:
                    nf += 1
                j += 1
            if nf > 1:
                grp += 1
                print("         START_PRINT 后连续 %d 组 [位图 + FLUSH]（一张标签一组）" % nf)
            i = j
        else:
            i += 1
    ok(grp > 0, "观察到 %d 处「单 START_PRINT + 多组 [位图+FLUSH]」连打结构" % grp)


# ---------------------------------------------------------------- 5. 设备应答
print("\n5) 真实设备应答 device-responses.bin")
dr_path = os.path.join(CAP, "device-responses.bin")
if not os.path.exists(dr_path):
    print("  SKIP  文件不存在")
else:
    buf = open(dr_path, "rb").read()
    frames = parse(buf)
    ok(all(x[3] for x in frames), "%d 帧 CRC 全部通过" % len(frames))

    # 脱敏检查：GET_SN 应答必须全是等长占位符，不能出现真实序列号
    sn = [x for x in frames if x[0] == CMD["GET_SN"] + 1]
    ok(sn and all(x[2] == b"0" * 11 for x in sn),
       "序列号已脱敏为等长占位（%d 个 GET_SN 应答）" % len(sn))

    # 真应答 cmd = 请求 cmd + 1；之后跟随一份原请求的回显
    real = [x for x in frames if (x[0] - 1) in NAMES]
    echo = [x for x in frames if x[0] in NAMES and len(x[2]) <= 3]
    ok(real and echo, "同时存在真应答(%d)与回显(%d)" % (len(real), len(echo)))

    name = [x for x in frames if x[0] == CMD["GET_NAME"] + 1]
    ok(name and name[0][2] == b"XiangYinBao_X1", "GET_NAME 应答 = XiangYinBao_X1")

    bat = [x for x in frames if x[0] == CMD["GET_BATTERY"] + 1]
    ok(bat and 0 <= bat[0][2][0] <= 100, "GET_BATTERY 应答 = %d%%（在 0~100 内）"
       % (bat[0][2][0] if bat else -1))

    ok(sn[0][2].isdigit() and len(sn[0][2]) == 11, "GET_SN 应答为 11 位数字")

    st = [x for x in frames if x[0] == CMD["STATUS"] + 1]
    ok(st and len(st[0][2]) == 3, "STATUS 应答 3 字节 = %s"
       % (st[0][2].hex(" ").upper() if st else "-"))

    sp = [x for x in frames if x[0] == CMD["START_PRINT"] + 1]
    ok(sp and sp[0][2] == b"\x00\x00", "START_PRINT 应答 = 00 00")

    # HELLO 应答走标准 CRC32（与主机 HELLO 形成对照）
    he = [x for x in frames if x[0] == CMD["HELLO"]]
    ok(he and all(x[3] for x in he),
       "设备侧 HELLO 应答 %d 帧，标准 CRC32 通过（与主机侧形成对照）" % len(he))

# ---------------------------------------------------------------- 6. 位图往返
print("\n6) 真实位图 -> 打印作业 -> 解析 往返")
bm_path = os.path.join(CAP, "bitmap-38rows.bin")
if not os.path.exists(bm_path):
    print("  SKIP  文件不存在")
else:
    img = open(bm_path, "rb").read()
    rows = len(img) // WIDTH_BYTES
    ok(len(img) == rows * WIDTH_BYTES, "位图 %d 字节 = %d 行 x 48" % (len(img), rows))

    for band in (24, 16, 12):
        parts = [HELLO_FRAME, frame(CMD["START_PRINT"], 7, b"\x00")]
        sub = 7
        step = band * WIDTH_BYTES
        for off in range(0, len(img), step):
            sub += 1
            parts.append(frame(CMD["BITMAP"], sub, img[off:off + step]))
        sub += 1
        parts.append(frame(CMD["FLUSH"], sub, FLUSH_PAYLOAD))
        job = b"".join(parts)

        parsed_ = parse(job)
        bmf = [x for x in parsed_ if x[0] == CMD["BITMAP"]]
        rebuilt = b"".join(x[2] for x in bmf)
        n_expect = -(-rows // band)
        # HELLO 的校验字段非 CRC32，校验时排除
        nh = [x for x in parsed_ if x[0] != CMD["HELLO"]]
        ok(all(x[3] for x in nh)
           and len(bmf) == n_expect
           and rebuilt == img,
           "band=%2d 行 -> %d 带，CRC 全过，位图零损失" % (band, len(bmf)))

    # 官方分带（30 行/带）也能零损失还原
    band = 30
    parts = [HELLO_FRAME, frame(CMD["START_PRINT"], 7, b"\x00")]
    sub = 7
    step = band * WIDTH_BYTES
    for off in range(0, len(img), step):
        sub += 1
        parts.append(frame(CMD["BITMAP"], sub, img[off:off + step]))
    sub += 1
    parts.append(frame(CMD["FLUSH"], sub, FLUSH_PAYLOAD))
    parsed_ = parse(b"".join(parts))
    bmf = [x for x in parsed_ if x[0] == CMD["BITMAP"]]
    ok(len(bmf) == 2 and len(bmf[0][2]) // WIDTH_BYTES == 30
       and len(bmf[1][2]) // WIDTH_BYTES == 8
       and b"".join(x[2] for x in bmf) == img,
       "band=30 行 -> 30 + 8 两带，与官方抓包的分带完全一致")

print("\n" + ("❌ %d 项失败" % fail if fail else "✅ 全部通过"))
sys.exit(1 if fail else 0)
