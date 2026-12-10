# 得力「相印宝 X1」跨平台打印模块

经**真机实测验证**（2026-12-10，设备 `XiangYinBao_X1_7B02` @ `00:15:83:1A:7B:02`）的完整打印链路，协议结论来自三个开源逆向项目的合并与现场修正：

| 项目 | 贡献 |
|---|---|
| laishouchao/deli-xiangyinbao-x1-reverse | 帧格式 + 抓包验证 + ISSC 通道 |
| dnegrisolli/deli-xiangYinBao-x1-printer | SPP 打印应用（其 0x355B2E21 初值结论有误，实测修正为 0x35769521） |
| yhn666/xiangyinbao-x1-tool | HPRT ff00 通道 + 状态位含义 |

## 目录

```
python/xyb.py          跨平台 PC 端 CLI（Windows/macOS/Linux，bleak）—— 已真机验证
js/xyb-protocol.js     纯协议核心（小程序/Node/浏览器通用）—— 已对照真机字节回归测试
js/xyb-ble-mp.js       微信小程序 wx.* BLE 适配层
js/render-label.js     小程序 Canvas → 384px 1bpp 位图渲染助手
js/test-protocol.js    协议回归测试（node test-protocol.js，无需硬件）
```

## 协议速查（实测修正版）

```
帧格式:  02 | cmd | seq | len(LE16) | payload | crc32(LE) | 03
         CRC32 = zlib 标准 CRC32；HELLO 帧初值 0x355B2E21
位图:    384 点宽 = 48 字节/行, MSB 在前, 1=黑, 203dpi
应答:    真应答 cmd = 请求cmd+1，紧跟一帧请求回显（解析时跳过）
打印:    HELLO(seq=0) -> START_PRINT(0x0C,00) -> BITMAP(0x00,≤30行/帧) -> FEED(0x1A, le16(240))
```

| cmd | 名称 | 载荷 | 应答 |
|---|---|---|---|
| 0x18 | HELLO | 固定 14 字节帧 | ack 载荷 00=新会话 / 03=复用会话（均无害） |
| 0x06 | GET_NAME | 00 | `XiangYinBao_X1` |
| 0x10 | GET_BATTERY | 00 | 1 字节电量%（实测 70） |
| 0x0A | GET_SN | 00 | 序列号 ASCII（实测 59522817255） |
| 0x04 | STATUS | 00 | 3 字节（实测 01 02 17；首字节 0x01=缺纸位） |
| 0x0C | START_PRINT | 00 | `00 00` |
| 0x00 | BITMAP | rows×48 | **无应答，不要等** |
| 0x1A | FEED | le16(点数) | 1 字节 |

## 真机实测发现的坑（内置在模块里，集成时别绕过）

1. **BLE 通道有两套**（设备同时广播）：HPRT `ff00/ff02/ff01` 和 ISSC `49535343-fe7d/8841/1e4d`。
   **优先用 HPRT**：ISSC 通道在多次会话后 HELLO 会卡死（ack=03 且逐渐无响应），HPRT 每次都是全新会话。
2. **写入必须 Write Request**（bleak `response=True` / 小程序 `writeType: 'write'`）。
   用 writeNoResponse 时查询帧正常、位图被静默丢弃 —— 「查电量正常一打印没反应」就是这个。
3. **订阅通知后等 500ms 再发数据**，立即发送可能丢通知。
4. **HELLO 无应答不算失败**：部分固件对重复 HELLO 保持沉默，后续指令仍正常。用 GET_NAME 验证活性。
5. **BLE 分包节奏**：按 MTU-3 分块 + 每次写后 ~20ms；出纸卡顿就调小带行数（30→16→12）。
6. **HELLO 帧**是固定 14 字节（`0218000400219576351cdf442103`），seq=0，别用通用组帧算它的 CRC。
7. 小程序连接时**务必缓存 characteristics 的 properties**，从缓存恢复连接时不带 properties 会退化成 noResponse 写入。

## 小程序集成

```js
const XYBPrinter = require('./js/xyb-ble-mp.js')
const { renderLabel } = require('./js/render-label.js')

const printer = new XYBPrinter()

// 1. 扫描（用户点"连接打印机"时）
const devices = await printer.scan()
// => [{deviceId, name: 'XiangYinBao_X1_7B02', rssi}]

// 2. 连接（自动探测通道 + 握手 + 活性验证）
await printer.connect(devices[0].deviceId)
const info = await printer.query()   // {name, battery, sn, status, statusFlags}

// 3. 渲染标签（wxml 里放 <canvas type="2d" id="labelCanvas">）
const { bitmap, rows } = await renderLabel(canvasNode, {
  lines: ['A-01-03', '螺丝 M4x20'],
  fontSize: 32
})

// 4. 打印
await printer.printBitmap(bitmap, rows, (sent, total) => {
  wx.showLoading({ title: `${sent}/${total}` })
})
await printer.disconnect()
```

manifest 要求：`app.json` 无需特殊权限；如需后台打印可加 `"requiredBackgroundModes": ["bluetooth"]`。

二维码：小程序无内置 QR，可用 weapp-qrcode-canvas-2d 先画到另一个 canvas，再通过
`renderLabel(canvas, { lines, qrCanvas: qrCanvasNode })` 拼接。

## PC 端 CLI（测试/运维用）

```bash
pip install bleak pillow segno
python python/xyb.py scan                        # 自动发现
python python/xyb.py query                       # 电量/序列号/状态
python python/xyb.py text "标题" "内容" --qr URL  # 文字标签
python python/xyb.py image photo.png             # 图片标签（自动缩放+二值化）
python python/xyb.py text "标题" "内容" --preview out.png --dry   # 只出预览
```

## 已验证清单

- [x] 真机扫描/自动发现（名称 + 00:15:83 前缀过滤）
- [x] HPRT 通道握手 + 设备名/电量 70%/序列号/状态查询
- [x] 153 行文字标签真机打印成功（出纸流畅）
- [x] JS 协议核心与真机字节序列回归测试全通过
- [x] HELLO ack 03（复用会话）不影响后续指令
