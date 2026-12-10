/**
 * JS 打印链路真机测试（协议核心 100% 走 xyb-protocol.js）：
 *   QR 矩阵(npm qrcode) + 文字条带(text-strip.bin) -> 排版 384px 位图
 *   -> buildPrintJob 组帧 -> 写出 job.bin（[len LE16][frame]...）+ bitmap.raw
 * 发送由 python/send_js_frames.py 完成（仅当蓝牙传输层，不参与协议）。
 */
const fs = require('fs')
const QRCode = require('qrcode')
const P = require('./xyb-protocol.js')

const QR_DATA = 'https://workbuddy.cn'
const QR_TARGET = 176   // 二维码目标边长（含 4px 留白）
const PAD = 10          // 页面上下留白

async function main () {
  // 1. QR 矩阵
  const qr = QRCode.create(QR_DATA, { errorCorrectionLevel: 'M' })
  const n = qr.modules.size
  const m = Math.max(2, Math.floor((QR_TARGET - 8) / n))
  const qrPx = n * m + 8 // 四周 4px 静区
  console.log(`QR: ${n} modules, scale ${m}, render ${qrPx}px, data="${QR_DATA}"`)

  // 2. 文字条带（Python 光栅化的 1bpp）
  const strip = fs.readFileSync(__dirname + '/text-strip.bin')
  const tW = strip[0] | (strip[1] << 8)
  const tH = strip[2] | (strip[3] << 8)
  const tBw = (tW + 7) >> 3
  const tData = strip.subarray(4)
  console.log(`text strip: ${tW}x${tH}`)

  // 3. 排版：QR 左、文字右（垂直居中）
  const rows = Math.max(qrPx, tH) + PAD * 2
  const bitmap = new Uint8Array(rows * P.WIDTH_BYTES)
  const setDot = (x, y) => {
    if (x < 0 || x >= P.WIDTH_DOTS || y < 0 || y >= rows) return
    bitmap[y * P.WIDTH_BYTES + (x >> 3)] |= 0x80 >> (x & 7)
  }
  // QR
  const qrX = 12, qrY = (rows - qrPx) >> 1
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      if (!qr.modules.data[i * n + j]) continue
      for (let dy = 0; dy < m; dy++) {
        for (let dx = 0; dx < m; dx++) setDot(qrX + 4 + j * m + dx, qrY + 4 + i * m + dy)
      }
    }
  }
  // 文字条带
  const txX = 12 + qrPx + 8, txY = (rows - tH) >> 1
  for (let y = 0; y < tH; y++) {
    for (let x = 0; x < tW; x++) {
      if (tData[y * tBw + (x >> 3)] & (0x80 >> (x & 7))) setDot(txX + x, txY + y)
    }
  }

  // 4. 组帧（HELLO 由发送方握手负责，这里只组打印任务）
  const { frames, lastSeq } = P.buildPrintJob(bitmap, rows)
  const buf = []
  for (const f of frames) {
    const head = Buffer.from([f.length & 0xFF, (f.length >> 8) & 0xFF])
    buf.push(head, Buffer.from(f))
  }
  fs.writeFileSync('job.bin', Buffer.concat(buf))
  fs.writeFileSync('bitmap.raw', Buffer.from(bitmap))
  fs.writeFileSync('rows.txt', String(rows))

  // 5. 自检：HELLO 帧字节必须与真机抓包一致
  const hello = Buffer.from(P.HELLO_FRAME).toString('hex')
  if (hello !== '0218000400219576351cdf442103') throw new Error('HELLO frame mismatch: ' + hello)

  console.log(`label: ${P.WIDTH_DOTS}x${rows} rows, job frames: ${frames.length} (START + ${frames.length - 2} bands + FEED), lastSeq=${lastSeq}`)
  console.log('job.bin / bitmap.raw written')
}

main().catch(e => { console.error(e); process.exit(1) })
