/**
 * 得力「相印包 X1」私有打印协议
 * ---------------------------------------------------------------------------
 * 通过抓取官方 App 的蓝牙 HCI snoop 日志逆向得到（见 .tool/ 下的解析脚本）。
 * 同一套协议同时跑在 SPP(RFCOMM) 与 BLE(ISSC) 两条通道上，字节流完全一致。
 *
 * 帧格式（主机 -> 打印机）：
 *   02 CC SS L0 L1 <payload[L]> CRC0 CRC1 CRC2 CRC3 03
 *    02          起始符
 *    CC          命令字
 *    SS          序号（每发一帧 +1，HELLO 后从 1 重新计数）
 *    L0 L1       载荷长度（小端 16 位）
 *    payload     L 字节
 *    CRC0..3     CRC32(payload) 小端（zlib.crc32，初始 0xFFFFFFFF，结果异或 0xFFFFFFFF）
 *    03          结束符
 *
 * 打印机应答同样是该帧结构，命令字 = 请求命令字 + 1。
 *
 * 位图：384 点宽（48 字节/行），1 bit = 1 点，MSB 在前，1 = 黑。
 * ---------------------------------------------------------------------------
 */

/* ------------------------------ CRC32 ------------------------------ */

let CRC_TABLE = null

function crcTable () {
  if (CRC_TABLE) return CRC_TABLE
  const t = new Uint32Array(256)
  for (let i = 0; i < 256; i++) {
    let c = i
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1)
    t[i] = c >>> 0
  }
  CRC_TABLE = t
  return t
}

function crc32 (u8) {
  const t = crcTable()
  let c = 0xFFFFFFFF
  for (let i = 0; i < u8.length; i++) c = t[(c ^ u8[i]) & 0xFF] ^ (c >>> 8)
  return (c ^ 0xFFFFFFFF) >>> 0
}

/* ------------------------------ 命令字 ------------------------------ */

const CMD = {
  HELLO: 0x18,        // 握手，载荷 = 4 字节本机标识
  BITMAP: 0x00,       // 位图带，载荷 = rows * 48 字节
  START_PRINT: 0x0c,  // 开始一次打印作业，载荷 = 00
  FLUSH: 0x1a,        // 结束一页并走纸，载荷 = f0 00
  GET_NAME: 0x06,     // 设备名   -> 应答 "XiangYinBao_X1"
  GET_BATTERY: 0x10,  // 电量     -> 应答 1 字节百分比
  GET_SN: 0x0a,       // 序列号   -> 应答 ASCII
  STATUS: 0x04,       // 状态     -> 应答 3 字节
  GET_INFO: 0x1f      // 设备信息 -> 应答 2 字节
}

const START = 0x02
const END = 0x03
const WIDTH_DOTS = 384
const WIDTH_BYTES = 48
// HELLO 帧：官方 App 每次连接/打印前固定发送，共 14 字节。
// 2026-12 已破解：校验字段 = CRC32(payload, 密钥 0x35769521)，密钥即载荷本身的 le32。
// HELLO 实质是密钥握手：官方 App 提议新密钥 = 0x35769521 ^ 0x35769521 = 0，
// 因此后续所有帧都是标准 CRC32（初值 0）。见 docs/PROTOCOL.md 3.1 节。
const HELLO_TOKEN = [0x21, 0x95, 0x76, 0x35]
const HELLO_FRAME = new Uint8Array([
  0x02, 0x18, 0x00, 0x04, 0x00,
  0x21, 0x95, 0x76, 0x35,
  0x1c, 0xdf, 0x44, 0x21,
  0x03
])
const FLUSH_PAYLOAD = [0xf0, 0x00]

/* ------------------------------ 组帧 ------------------------------ */

/**
 * 构造一帧
 * @param {number} cmd 命令字
 * @param {number} sub 序号
 * @param {Uint8Array|number[]} payload
 * @returns {Uint8Array}
 */
function frame (cmd, sub, payload) {
  const p = payload instanceof Uint8Array ? payload : new Uint8Array(payload || [])
  const out = new Uint8Array(5 + p.length + 5)
  out[0] = START
  out[1] = cmd & 0xFF
  out[2] = sub & 0xFF
  out[3] = p.length & 0xFF
  out[4] = (p.length >> 8) & 0xFF
  out.set(p, 5)
  const c = crc32(p)
  const e = 5 + p.length
  out[e] = c & 0xFF
  out[e + 1] = (c >>> 8) & 0xFF
  out[e + 2] = (c >>> 16) & 0xFF
  out[e + 3] = (c >>> 24) & 0xFF
  out[e + 4] = END
  return out
}

function concat (list) {
  let n = 0
  list.forEach(c => { n += c.length })
  const out = new Uint8Array(n)
  let o = 0
  list.forEach(c => { out.set(c, o); o += c.length })
  return out
}

/* --------------------------- 会话序号管理 --------------------------- */

function createSession () {
  return { sub: 0 }
}

/** 每帧取一个序号；HELLO 会把计数清零 */
function nextSub (sess) {
  sess.sub = (sess.sub + 1) & 0xFF
  return sess.sub
}

function hello (sess) {
  sess.sub = 0
  return new Uint8Array(HELLO_FRAME)
}

/** 状态查询串：官方 App 每次打印前都会轮询这 6 项 */
function queryFrames (sess) {
  return [
    frame(CMD.GET_NAME, nextSub(sess), [0x00]),
    frame(CMD.GET_BATTERY, nextSub(sess), [0x00]),
    frame(CMD.GET_SN, nextSub(sess), [0x00]),
    frame(CMD.STATUS, nextSub(sess), [0x00]),
    frame(CMD.GET_NAME, nextSub(sess), [0x00]),
    frame(CMD.GET_INFO, nextSub(sess), [0x00])
  ]
}

/* ------------------------------ 打印作业 ------------------------------ */

/**
 * 组装一次完整打印：START_PRINT -> N 个位图带 -> FLUSH
 * @param {object} bitmap { widthPx, heightPx, widthBytes, data }
 * @param {object} opt { bandRows = 24, startSub = 7, feedFirst = false }
 * @returns {Uint8Array}
 */
function buildPrintJob (bitmap, opt) {
  opt = opt || {}
  const bandRows = opt.bandRows || 24
  const sub0 = opt.startSub == null ? 7 : opt.startSub
  const sess = { sub: sub0 - 1 }

  const chunks = [frame(CMD.START_PRINT, nextSub(sess), [0x00])]

  const wBytes = bitmap.widthBytes || WIDTH_BYTES
  const rows = bitmap.heightPx
  const bytesPerBand = bandRows * wBytes

  for (let off = 0; off < rows * wBytes; off += bytesPerBand) {
    const end = Math.min(rows * wBytes, off + bytesPerBand)
    chunks.push(frame(CMD.BITMAP, nextSub(sess), bitmap.data.subarray(off, end)))
  }

  chunks.push(frame(CMD.FLUSH, nextSub(sess), FLUSH_PAYLOAD))
  return concat(chunks)
}

/** 一次「握手 + 查询 + 打印」的完整字节流（官方 App 的完整节奏） */
function buildJobWithHandshake (bitmap, opt) {
  const sess = createSession()
  const parts = [hello(sess)]
  if (!opt || opt.query !== false) parts.push(...queryFrames(sess))
  parts.push(buildPrintJob(bitmap, Object.assign({}, opt, { startSub: nextSub(sess) + 1 })))
  return concat(parts)
}

/* ------------------------------ 应答解析 ------------------------------ */

/**
 * 从 notify 收到的字节流里解析出完整帧
 * @param {Uint8Array} buf
 * @returns {Array<{cmd:number, sub:number, payload:Uint8Array, ok:boolean}>}
 */
function parseFrames (buf) {
  const out = []
  let i = 0
  while (i + 10 <= buf.length) {
    if (buf[i] !== START) { i++; continue }
    const cmd = buf[i + 1]
    const sub = buf[i + 2]
    const len = buf[i + 3] | (buf[i + 4] << 8)
    const end = i + 5 + len + 5
    // 长度离谱、超出缓冲区、或结尾不是 0x03 —— 都说明这个 0x02 只是数据里偶然出现的字节，
    // 往前挪一字节继续找。
    // ⚠ 这里必须 continue 而不是 break：BLE 通知会分片，流中间可能夹着半截帧或噪声，
    //   一旦 break 就会把后面所有完好的帧全部丢掉。
    if (len > 4096 || end > buf.length || buf[end - 1] !== END) { i++; continue }
    const payload = buf.subarray(i + 5, i + 5 + len)
    const want = buf[i + 5 + len] | (buf[i + 6 + len] << 8) | (buf[i + 7 + len] << 16) | ((buf[i + 8 + len] << 24) >>> 0)
    let ok = (crc32(payload) >>> 0) === (want >>> 0)
    // 主机 HELLO 是厂商固定帧（非 CRC32），按整帧比对
    if (!ok && cmd === CMD.HELLO && len === 4) {
      ok = true
      for (let k = 0; k < HELLO_FRAME.length; k++) {
        if (buf[i + k] !== HELLO_FRAME[k]) { ok = false; break }
      }
    }
    out.push({ cmd, sub, payload, ok })
    i = end
  }
  return out
}

function decodeAscii (u8) {
  let s = ''
  for (let i = 0; i < u8.length; i++) s += String.fromCharCode(u8[i])
  return s
}

module.exports = {
  CMD, WIDTH_DOTS, WIDTH_BYTES, HELLO_TOKEN, HELLO_FRAME,
  crc32, frame, concat,
  createSession, nextSub, hello, queryFrames,
  buildPrintJob, buildJobWithHandshake,
  parseFrames, decodeAscii
}
