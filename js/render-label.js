/**
 * 标签渲染助手（微信小程序 Canvas 2D → 1bpp 位图）
 * ---------------------------------------------------------------------------
 * 用法（自定义组件或 Page 内）：
 *   const { renderLabel, packBitmap } = require('./render-label.js')
 *   // wxml: <canvas type="2d" id="labelCanvas" style="width:384px;height:300px"></canvas>
 *   const query = wx.createSelectorQuery()
 *   query.select('#labelCanvas').fields({ node: true, size: true }).exec(async res => {
 *     const canvas = res[0].node
 *     const { bitmap, rows } = await renderLabel(canvas, {
 *       lines: ['A-01-03', '螺丝 M4x20'],
 *       fontSize: 32,
 *       qr: 'https://example.com/A01'   // 可选
 *     })
 *     // bitmap/rows 直接交给 XYBPrinter.printBitmap(bitmap, rows)
 *   })
 *
 * 原理：离屏按 384px 宽绘制白底黑字 → getImageData → 阈值 128 打包 1bpp
 * （每行 48 字节，MSB 在前，1=黑）。
 */

const P = require('./xyb-protocol.js')

const WIDTH = P.WIDTH_DOTS  // 384

/**
 * 渲染标签
 * @param {Canvas} canvas 小程序 type="2d" 的 canvas 节点
 * @param {object} opt { lines: string[], fontSize=32, qr?: string, qrSize?=200, margin?=12 }
 * @returns {Promise<{bitmap: Uint8Array, rows: number}>}
 */
async function renderLabel (canvas, opt) {
  const opt2 = opt || {}
  const fontSize = opt2.fontSize || 32
  const margin = opt2.margin === undefined ? 12 : opt2.margin
  const lines = opt2.lines || ['']

  const ctx = canvas.getContext('2d')

  // 先量文字换行，再定高度
  ctx.font = `${fontSize}px sans-serif`
  const maxW = WIDTH - margin * 2
  const wrapped = []
  for (const raw of lines) {
    let cur = ''
    for (const ch of String(raw)) {
      if (ctx.measureText(cur + ch).width <= maxW) cur += ch
      else { if (cur) wrapped.push(cur); cur = ch }
    }
    wrapped.push(cur)
  }
  const lineH = Math.round(fontSize * 1.35)
  const qrSize = opt2.qr ? (opt2.qrSize || 200) : 0
  const height = Math.max(1, wrapped.length * lineH + margin * 2 + (qrSize ? qrSize + 14 : 0))

  // 设置 canvas 物理像素
  const dpr = 1 // 打印按 1:1 点阵，不做 dpr 缩放
  canvas.width = WIDTH
  canvas.height = height

  // 白底
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, WIDTH, height)

  // 文字（黑）
  ctx.fillStyle = '#000000'
  ctx.font = `${fontSize}px sans-serif`
  ctx.textBaseline = 'top'
  let y = margin
  for (const line of wrapped) {
    ctx.fillText(line, margin, y)
    y += lineH
  }

  // 可选二维码：小程序无内置 QR，需引入 weapp-qrcode-canvas-2d 之类库，
  // 这里预留接口：传入 opt.qrCanvas（已画好二维码的 canvas）则拼接。
  if (opt2.qrCanvas) {
    const qctx = opt2.qrCanvas.getContext('2d')
    const qd = qctx.getImageData(0, 0, qrSize, qrSize)
    ctx.putImageData(qd, (WIDTH - qrSize) / 2 | 0, y + 8)
  }

  const img = ctx.getImageData(0, 0, WIDTH, height)
  const { bitmap, rows } = packBitmap(img.data, WIDTH, height)
  return { bitmap, rows }
}

/**
 * RGBA 像素 → 1bpp（1=黑，阈值 128）
 * 也可直接用于任意已缩放到 384 宽的图像数据。
 */
function packBitmap (rgba, w, h) {
  const bytesPerRow = P.WIDTH_BYTES
  const bitmap = new Uint8Array(bytesPerRow * h)
  for (let y = 0; y < h; y++) {
    const base = y * bytesPerRow
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4
      const alpha = rgba[i + 3]
      // 透明视为白；不透明的暗像素为黑
      const gray = alpha < 128 ? 255 : (rgba[i] * 299 + rgba[i + 1] * 587 + rgba[i + 2] * 114) / 1000
      if (gray < 128) bitmap[base + (x >> 3)] |= 0x80 >> (x & 7)
    }
  }
  return { bitmap, rows: h }
}

module.exports = { renderLabel, packBitmap, WIDTH }
