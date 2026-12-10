# 得力「相印宝 X1」蓝牙打印协议逆向

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Deli XiangYinBao X1** 便携标签打印机的私有蓝牙打印协议 —— 完整逆向、可复现、带真实抓包样本与双向验证。

> 不是 ESC/POS，不是 TSPL，是厂商私有帧。本文档把每一字节都对上了。

---

## 这个仓库能做什么

- **从电脑直接打标签**，不需要官方 App、不需要手机
- 完整协议规格（帧格式、命令字、CRC 算法、打印节奏、位图编码）
- Python 与 JavaScript 两份参考实现
- 原始抓包样本 + 逐帧校验的回归测试
- 可复现的逆向流程（HCI snoop → 剥 RFCOMM → 还原应用层字节流）

**一句话验证成果**：`python python/xyb.py scan` 找到打印机后
`python python/xyb.py text "A-01-03" "螺丝 M4x20"`，标签就出来了。

---

## 快速开始

```bash
pip install bleak pyserial pillow segno

python python/xyb.py scan                    # 扫描并识别打印机（自动过滤 XiangYinBao / 00:15:83）
python python/xyb.py query                   # 握手 + 查设备名 / 电量 / 序列号 / 状态
python python/xyb.py text "A-01-03" "螺丝 M4"  # 打一张纯文字标签
python python/xyb.py text "A-01-03" "M4x20" --qr "https://example.com/A01"
python python/xyb.py image photo.png         # 图片标签（自动缩放 + 二值化）
python python/xyb.py text "标题" "内容" --preview out.png --dry   # 只出预览不打印
```

`xyb.py` 是一体化 CLI（2026-12 真机验证版）：自动扫描、自动探测 HPRT/ISSC 双通道、
强制 Write Request、HELLO CRC 已按 3.1 节密钥实现。老的 `xyb_pc.py`（BLE + SPP 手工通道）仍然可用。

常用开关：

| 开关 | 作用 |
| --- | --- |
| `--addr MAC` | 指定 BLE 地址，跳过扫描 |
| `--spp COM5` | 走经典蓝牙串口（需先在系统里配对打印机） |
| `--band 24` | 每个位图带的行数，**打不全就调小**（16 / 12） |
| `--dry --preview` | 只渲染位图存成 PNG，不连接打印机 |
| `--font 22` `--center` | 字号与居中 |
| `--copies N` | 连打 N 张 |

> 扫不到打印机时依次确认：**打印机开机** → **手机 App 已断开**（BLE 被占就不再广播）→ **距离 < 1 米**。

不用打印机也能验证协议：

```bash
python tests/test_protocol.py       # CRC 往返 + 真实抓包逐帧校验，无需硬件
node   tests/test_protocol.js       # 同一套断言的 JS 版
```

---

## 协议速查

```
帧格式： 02 CC SS L0 L1 <payload[L]> CRC32(payload,LE) 03
         HELLO 帧 CRC 初值 = 密钥 0x35769521（载荷即 le32(密钥)），其余帧初值 0
位图：   384 点宽 = 48 字节/行，MSB 在前，1 = 黑
应答：   真应答 cmd = 请求 cmd + 1；之后还会回显一份原请求
```

| cmd | 名称 | 载荷 | 应答 |
| --- | --- | --- | --- |
| `0x18` | HELLO | 固定 14 字节帧 | ack：`00` 新会话 / `03` 复用会话 |
| `0x06` | GET_NAME | `00` | `XiangYinBao_X1` |
| `0x10` | GET_BATTERY | `00` | 电量 % |
| `0x0A` | GET_SN | `00` | 序列号 ASCII |
| `0x04` | STATUS | `00` | 3 字节（首字节含缺纸/过热/开盖等位） |
| `0x1F` | GET_INFO | `00` | 2 字节 |
| `0x0C` | START_PRINT | `00` | `00 00` |
| `0x00` | BITMAP | `rows × 48` 字节 | 无 |
| `0x1A` | FEED | `le16(点数)` | 1 字节 |

打印节奏：`HELLO` → 6 次状态轮询 → `START_PRINT` → `BITMAP` 带 × N → `FEED`（走纸 240 点 ≈ 30mm）。

**完整规格见 [`docs/PROTOCOL.md`](docs/PROTOCOL.md)。**

## 微信小程序集成

仓库自带可直接放进小程序的三件套（协议已真机验证）：

| 文件 | 说明 |
| --- | --- |
| `js/xyb-protocol.js` | 纯协议核心（组帧/CRC/打印任务/流解析），零平台依赖 |
| `js/xyb-ble-mp.js` | `wx.*` BLE 适配层（扫描/连接/通道探测/握手/打印） |
| `js/render-label.js` | Canvas 2D 标签渲染 → 384px 1bpp 位图 |

```js
const XYBPrinter = require('./js/xyb-ble-mp.js')
const { renderLabel } = require('./js/render-label.js')

const printer = new XYBPrinter()
await printer.scan()                  // → [{deviceId, name, rssi}]
await printer.connect(id)             // 自动探测通道 + 握手
const info = await printer.query()    // {name, battery, sn, status}
const { bitmap, rows } = await renderLabel(canvas, { lines: ['A-01', '内容'] })
await printer.printBitmap(bitmap, rows)
```

要点与坑详见 [`docs/MINI-PROGRAM.md`](docs/MINI-PROGRAM.md)；协议回归测试 `node js/test-protocol.js`（无需硬件）。

**JS 协议核心已真机验证**（2026-12）：`js/test-print-js.js` 用 npm `qrcode` 生成
二维码矩阵、与文字条带并排排版，经 `buildPrintJob` 组帧后由
`python/send_js_frames.py`（纯蓝牙传输层，不参与协议）发往真机，
成功打印「二维码 + 旁边一行字」标签。复现：

```bash
cd js && npm install qrcode && node test-print-js.js   # 组版 + 组帧 -> job.bin
python python/send_js_frames.py                        # 发往真机打印
```

---

## 目录结构

```
docs/PROTOCOL.md        完整协议规格（核心成果）
docs/REVERSING-NOTES.md 逆向过程复盘与踩坑记录
docs/MINI-PROGRAM.md    微信小程序集成指南
python/xyb.py           一体化 CLI：扫描/查询/打印（2026-12 真机验证，双通道自动探测）
python/send_js_frames.py  JS 组帧结果(job.bin)真机发送脚本（纯蓝牙传输层）
python/xyb_pc.py        PC 端直连打印 CLI（BLE + SPP 手工通道）
python/xyb_ble.py       精简版 BLE 实测脚本
js/xyb.js               纯协议实现（无平台依赖，可直接跑在浏览器/小程序/Node）
js/xyb-protocol.js      协议核心（小程序三件套之一，含 HELLO CRC 密钥结论）
js/xyb-ble-mp.js        微信小程序 BLE 适配层（writeType=write 强制、通道探测）
js/render-label.js      Canvas 渲染文字 -> 384px 1bpp 位图
js/test-protocol.js     协议回归测试（对照真机抓包字节，无需硬件）
js/test-print-js.js     JS 全链路真机打印测试（QR+文字排版 -> job.bin）
js/xyb-protocol.js      小程序版协议核心（组帧/CRC/打印任务/流解析）
js/xyb-ble-mp.js        微信小程序 wx.* BLE 适配层
js/render-label.js      小程序 Canvas → 384px 1bpp 位图渲染
tools/extract_stream.py HCI 抓包 → 应用层字节流
tools/xyb_proto.py      逐帧解码与 CRC 校验
tools/parse_btsnoop.py  btsnoop 文件解析
tools/parse_rfcomm.py   RFCOMM/SPP 帧解析
tools/sanitize_capture.py  抓包脱敏（替换序列号并重算 CRC）
captures/               真实抓包样本（已脱敏）
tests/                  协议回归测试（不需要打印机）
frida/                  Frida hook 脚本（抓不到 HCI 时用）
```

---

## 最隐蔽的五个坑

这些坑都曾让人误以为"协议算错了"，实际全是通道/固件行为问题：

1. **写类型必须是 Write Request。** 用 `writeNoResponse` 时小包正常、位图静默丢包，
   现象是「能查电量但打不出字」。
2. **RFCOMM 的 UIH 帧 `Control=0xFF` 时多 1 个 credit 字节**，帧头 5 字节不是 4 字节；
   帧尾 FCS 不计入数据。漏掉任何一个，字节流整体错位 1 字节，CRC 全崩。
3. **`FLUSH` 一页只发一次。** 发早了标签会被切成多张；多张连打时是
   `START_PRINT` + 多组 `[位图带 + FLUSH]`。
4. **HELLO 的 CRC 设备端会严格校验。** 初值用错（如误用固定常量 `0x355B2E21`）时
   设备静默丢弃、无任何应答 —— 必须用密钥 `0x35769521`（见 PROTOCOL.md 3.1 节）。
   好在 HELLO 无应答不致命，查询指令仍正常，可用 GET_NAME 验证链路活性。
5. **BLE 订阅通知后等 500ms 再发数据。** 立即发送可能丢通知；另外固件同时暴露
   HPRT(`ff00`) 与 ISSC(`49535343`) 两套透传服务，反复重连时 HPRT 更稳。

细节见 [`docs/REVERSING-NOTES.md`](docs/REVERSING-NOTES.md)。

---

## English

A complete, verifiable reverse engineering of the **Deli XiangYinBao X1** portable label
printer's proprietary Bluetooth protocol.

- Frame format: `02 CC SS L0 L1 <payload> CRC32(payload, LE) 03`
- Bitmap: 384 dots wide (48 bytes/row), MSB first, `1` = black
- Response rule: real reply has `cmd = request cmd + 1`, followed by an echo of the request
- Print sequence: `HELLO` → 6 stat polls → `START_PRINT` → `BITMAP` bands → `FLUSH` (once per label)
- Works over both BLE (ISSC transparent UART) and classic Bluetooth SPP (RFCOMM DLCI 2)
- **Must use Write Request**, not Write Command — otherwise bitmap writes are silently dropped

Print from a PC without the vendor app:

```bash
pip install bleak pyserial pillow segno
python python/xyb_pc.py scan
python python/xyb_pc.py label "A-01-03" "M4x20 screw" --qr "https://example.com/A01" --title "Box"
```

Full specification: [`docs/PROTOCOL.md`](docs/PROTOCOL.md) (written in Chinese;
the byte-level tables and code are language-neutral).

---

## 致谢

逆向结论的交叉验证受益于以下独立项目（不同固件/通道视角，结论互相印证）：

- [yhn666/xiangyinbao-x1-tool](https://github.com/yhn666/xiangyinbao-x1-tool) —— HPRT(`ff00`) 通道、HELLO 密钥 `0x35769521` 握手语义、状态位含义、浓度档位
- [dnegrisolli/deli-xiangYinBao-x1-printer](https://github.com/dnegrisolli/deli-xiangYinBao-x1-printer) —— Windows/macOS SPP 打印应用（注意其文档中 HELLO CRC 初值 `0x355B2E21` 有误，正确值是 `0x35769521`）

2026-12 真机实测更新：HELLO CRC 破解、双通道发现、HPRT 优先策略、小程序三件套。

## 免责声明

本项目仅用于**互操作性研究与学习**：让用户能在自己拥有的设备上打印自己需要的内容。
所有信息均来自对公开销售设备的黑盒观测，不含任何厂商私有代码或密钥。

请自行承担使用风险。因误用导致的设备损坏或保修失效，作者不承担责任。

本项目与得力集团（Deli）及其关联公司无任何关系，未获其授权或认可。
商标与设备名称归各自权利人所有。

## License

[MIT](LICENSE)
