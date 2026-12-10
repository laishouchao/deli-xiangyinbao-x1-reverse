# 微信小程序集成指南

仓库自带的三个 JS 模块可以直接复制进你的小程序项目，无需打包器，`require()` 即用：

| 文件 | 职责 | 平台 |
| --- | --- | --- |
| `js/xyb-protocol.js` | 纯协议核心：CRC32、组帧、打印任务组包、通知流解析 | 小程序 / Node / 浏览器 |
| `js/xyb-ble-mp.js` | `wx.*` BLE 适配层：扫描、连接、通道探测、握手、查询、打印 | 微信小程序 |
| `js/render-label.js` | Canvas 2D 文字渲染 → 384px 1bpp 位图 | 微信小程序 |

协议回归测试：`node js/test-protocol.js`（无需打印机）。

## 快速接入

### 1. 页面结构（wxml）

```xml
<canvas type="2d" id="labelCanvas" style="width: 384px; height: 160px;"></canvas>
<button bindtap="onScan">扫描打印机</button>
<button bindtap="onPrint">打印</button>
```

### 2. 连接与打印（Page/Component）

```js
const XYBPrinter = require('./js/xyb-ble-mp.js')
const { renderLabel } = require('./js/render-label.js')

Page({
  async onScan() {
    const printer = new XYBPrinter()
    const devices = await printer.scan()   // [{deviceId, name: 'XiangYinBao_X1_7B02', rssi}]
    // 名称含 XiangYinBao 或 MAC 前缀 00:15:83 的设备会被自动过滤出来
    await printer.connect(devices[0].deviceId)   // 自动探测 HPRT/ISSC 通道 + 握手
    const info = await printer.query()
    console.log(info)  // {name, battery, sn, status, statusFlags}
    this.printer = printer
  },

  async onPrint() {
    const query = wx.createSelectorQuery()
    query.select('#labelCanvas').fields({ node: true, size: true }).exec(async res => {
      const canvas = res[0].node
      const { bitmap, rows } = await renderLabel(canvas, {
        lines: ['A-01-03', '螺丝 M4x20'],
        fontSize: 32,
      })
      await this.printer.printBitmap(bitmap, rows, (sent, total) => {
        wx.showLoading({ title: `${sent}/${total}`, mask: true })
      })
      wx.hideLoading()
    })
  },
})
```

### 3. 二维码

小程序没有内置 QR 生成。推荐 [weapp-qrcode-canvas-2d](https://github.com/qualitydeveloper/weapp-qrcode-canvas-2d)：
先画到一个隐藏 canvas，再通过 `renderLabel(canvas, { lines, qrCanvas: qrCanvasNode })` 拼接到标签上。

## 内置解决的坑（不要绕过模块自己写）

1. **Write Request 强制**：所有写入都带 `writeType: 'write'`。用 `writeNoResponse` 时
   查询帧正常、位图被静默丢弃 —— 症状是「查电量正常，一打印毫无反应」。
   另外连接时务必保存 `getBLEDeviceCharacteristics` 返回的 `properties`，
   从缓存恢复连接时缺少 `properties.write` 会退化成 noResponse 写入。
2. **双通道自动探测**：固件同时暴露 HPRT(`0000FF00-…/FF02/FF01`) 与 ISSC(`49535343-…/8841/1E4D`)
   两套透传服务。适配层优先 HPRT —— 反复重连实测 ISSC 通道可能出现 HELLO 无应答，
   HPRT 每次连接都是全新会话（ack=`00`）。
3. **HELLO 处理**：CRC 用密钥 `0x35769521` 计算（见 PROTOCOL.md 3.1）；应答载荷
   `00`（新会话）/`03`（复用会话）都不校验，链路活性用 GET_NAME 验证。HELLO 无应答
   不算失败 —— 部分固件对重复 HELLO 保持沉默，后续指令仍正常。
4. **订阅后 500ms 再发数据**：立即发送可能丢通知。
5. **应答规律**：设备对每个请求回两帧（真应答 cmd+1 + 回显原帧），适配层自动跳过回显；
   BITMAP 帧无应答、不要等待。
6. **写入节奏**：每帧间隔约 15~20ms；出纸卡顿就把 `buildPrintJob` 的 `bandRows`
   从 30 降到 16 / 12（`printBitmap(bitmap, rows, onProgress, { bandRows: 16 })`）。

## API 速查

### XYBPrinter（js/xyb-ble-mp.js）

| 方法 | 说明 |
| --- | --- |
| `scan(timeout=6000)` | 扫描并过滤打印机，返回 `[{deviceId, name, rssi}]` |
| `connect(deviceId)` | 连接 + 通道探测 + 订阅通知 + 握手 |
| `query()` | 返回 `{name, battery, sn, status, statusFlags}` |
| `printBitmap(bitmap, rows, onProgress?)` | 完整打印一页（START_PRINT → 位图带 → FEED） |
| `disconnect()` | 断开连接并关闭蓝牙适配器 |

### renderLabel（js/render-label.js）

| 参数 | 说明 |
| --- | --- |
| `lines` | 文字行数组（自动按 384px 宽换行） |
| `fontSize` | 字号（px），默认 32 |
| `margin` | 左右边距，默认 12 |
| `qrCanvas` | 可选，已画好二维码的 canvas 节点，拼接在文字下方 |

返回 `{bitmap: Uint8Array, rows: number}`，直接传给 `printBitmap`。

## `app.json` 说明

无需特殊权限声明。如需退到后台继续打印，可加：

```json
{ "requiredBackgroundModes": ["bluetooth"] }
```

## 真机验证记录（2026-12-10）

- 设备：`XiangYinBao_X1_7B02`（`00:15:83:1A:7B:02`）
- HPRT 通道握手 ack=`00`，GET_NAME/电量(70%)/序列号/状态查询全部正常
- 153 行文字标签真机出纸流畅
- PC 端（bleak）与协议层字节流一致性由 `tests/` 与 `js/test-protocol.js` 双重回归覆盖
