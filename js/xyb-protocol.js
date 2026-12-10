/**
 * 得力「相印宝 X1」打印协议核心（纯 JS，零平台依赖）
 * ---------------------------------------------------------------------------
 * 可直接用于微信小程序 / Node / 浏览器。
 * 协议经真机实测验证（2026-12），来源为三个开源逆向项目的结论合并：
 *   - laishouchao/deli-xiangyinbao-x1-reverse
 *   - dnegrisolli/deli-xiangYinBao-x1-printer
 *   - yhn666/xiangyinbao-x1-tool
 *
 * 帧格式: 02 | cmd | seq | len(LE16) | payload | crc32(LE) | 03
 *   - crc32 = zlib CRC32（初值 0）；HELLO 帧初值 0x355B2E21（官方 APK Tools.crcKey）
 *   - seq 从 1 开始每帧 +1（HELLO 帧 seq=0）
 * 位图: 384 点宽 = 48 字节/行, MSB 在前, 1=黑
 * 应答: 真应答 cmd = 请求 cmd+1；随后紧跟一帧请求回显（cmd 不变）
 * 打印节奏: HELLO -> [查询] -> START_PRINT(0x0C,00) -> BITMAP(0x00,≤30行/帧) -> FEED(0x1A,le16(240))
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

function crc32 (u8, init) {
  const t = crcTable()
  let c = (init === undefined ? 0xFFFFFFFF : (init ^ 0xFFFFFFFF)) >>> 0
  for (let i = 0; i < u8.length; i++) c = t[(c ^ u8[i]) & 0xFF] ^ (c >>> 8)
  return (c ^ 0xFFFFFFFF) >>> 0
}

/* ------------------------------ 常量 ------------------------------ */

const CMD = {
  BITMAP: 0x00,       // 位图带（≤30 行 = 1440 字节）
  STATUS: 0x04,       // 查状态
  GET_NAME: 0x06,     // 查设备名
  GET_SN: 0x0A,       // 查序列号
  START_PRINT: 0x0C,  // 开始打印
  GET_BATTERY: 0x10,  // 查电量
  FEED: 0x1A,         // 走纸
  GET_INFO: 0x1F,     // 查固件信息
  HELLO: 0x18         // 握手
}

const START = 0x02
const END = 0x03
const WIDTH_DOTS = 384   // 48mm @ 203dpi
const WIDTH_BYTES = 48
const ROWS_PER_BAND = 30 // 官方分带上限；打不全可调小（16/12）
const FEED_DOTS = 240    // 打完走纸 240 点 ≈ 30mm（官方固定值）
/** HELLO 帧 CRC 初值（实测反解确认：zlib.crc32(payload, 0x35769521) = 0x2144DF1C） */
const HELLO_CRC_KEY = 0x35769521

/**
 * HELLO 固定帧 = frame(0x18, 0, le32(0x35769521), hello=true)
 * 即 02 18 00 04 00 21 95 76 35 1C DF 44 21 03（与官方 App 抓包逐字节一致）
 */
const HELLO_FRAME = frame(CMD.HELLO, 0, new Uint8Array([
  0x21, 0x95, 0x76, 0x35  // le32(0x35769521) —— 当前 CRC 密钥自身
]), true)

/* ------------------------------ 组帧 ------------------------------ */

function frame (cmd, seq, payload, hello) {
  const p = payload instanceof Uint8Array ? payload : new Uint8Array(payload || [])
  const out = new Uint8Array(5 + p.length + 5)
  out[0] = START
  out[1] = cmd & 0xFF
  out[2] = seq & 0x7F
  out[3] = p.length & 0xFF
  out[4] = (p.length >> 8) & 0xFF
  out.set(p, 5)
  const c = crc32(p, hello ? HELLO_CRC_KEY : 0)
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
  for (const c of list) n += c.length
  const out = new Uint8Array(n)
  let o = 0
  for (const c of list) { out.set(c, o); o += c.length }
  return out
}

/* --------------------------- 打印任务组包 --------------------------- */

/**
 * 组装一次完整打印: START_PRINT -> 位图带×N -> FEED
 * @param {Uint8Array} bitmap 位图（rows*48 字节，1=黑，MSB 在前）
 * @param {number} rows 行数
 * @param {object} opt { bandRows=30, feedDots=240, seqStart=1 } 返回 {frames, lastSeq}
 */
function buildPrintJob (bitmap, rows, opt) {
  opt = opt || {}
  const bandRows = opt.bandRows || ROWS_PER_BAND
  const feedDots = opt.feedDots === undefined ? FEED_DOTS : opt.feedDots
  let seq = (opt.seqStart || 1) - 1

  const chunks = [frame(CMD.START_PRINT, ++seq, [0x00])]
  const band = bandRows * WIDTH_BYTES
  for (let off = 0; off < rows * WIDTH_BYTES; off += band) {
    chunks.push(frame(CMD.BITMAP, ++seq, bitmap.subarray(off, Math.min(rows * WIDTH_BYTES, off + band))))
  }
  if (feedDots > 0) {
    const fp = new Uint8Array([(feedDots & 0xFF), ((feedDots >> 8) & 0xFF)])
    chunks.push(frame(CMD.FEED, ++seq, fp))
  }
  return { frames: chunks, lastSeq: seq }
}

/* --------------------------- 应答流解析 --------------------------- */

/**
 * 从通知字节流中切出完整帧（容忍分片/噪声）。
 * @param {Uint8Array|number[]} buf 累积缓冲
 * @returns {{frames: Array<{cmd,seq,payload:Uint8Array}>, rest: Uint8Array}}
 */
function parseStream (buf) {
  const b = buf instanceof Uint8Array ? buf : new Uint8Array(buf)
  const frames = []
  let i = 0
  while (i + 10 <= b.length) {
    if (b[i] !== START) { i++; continue }
    const len = b[i + 3] | (b[i + 4] << 8)
    const end = i + 5 + len + 5
    if (len > 4096 || end > b.length || b[end - 1] !== END) { i++; continue }
    frames.push({ cmd: b[i + 1], seq: b[i + 2], payload: b.slice(i + 5, i + 5 + len) })
    i = end
  }
  return { frames, rest: b.slice(i) }
}

function decodeAscii (u8) {
  let s = ''
  for (let i = 0; i < u8.length; i++) s += String.fromCharCode(u8[i])
  return s
}

/** 位标志解析（状态帧首字节） */
const STATUS_BITS = { 0x01: '缺纸', 0x02: '打印头过热', 0x04: '电量低', 0x08: '开盖', 0x10: '电池异常' }

module.exports = {
  CMD, START, END, WIDTH_DOTS, WIDTH_BYTES, ROWS_PER_BAND, FEED_DOTS,
  HELLO_CRC_KEY, HELLO_FRAME, STATUS_BITS,
  crc32, frame, concat, buildPrintJob, parseStream, decodeAscii
}
