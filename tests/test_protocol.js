/**
 * 相印包 X1 协议回归测试（JS 版，与 tests/test_protocol.py 断言一致）
 *
 *     node tests/test_protocol.js
 *
 * 需要 Node 14+，不需要打印机。纯本地校验 js/xyb.js 与 captures/ 抓包样本。
 */
const fs = require('fs')
const path = require('path')
const xyb = require('../js/xyb.js')

const CAP = path.join(__dirname, '..', 'captures')
let fail = 0
const ok = (cond, msg) => {
  console.log((cond ? '  PASS  ' : '  FAIL  ') + msg)
  if (!cond) fail++
}
const read = f => new Uint8Array(fs.readFileSync(path.join(CAP, f)))
const has = f => fs.existsSync(path.join(CAP, f))

/* ---------------------------------------------------------- 1. CRC32 */
console.log('1) CRC32 与已知值对照')
;[[[0x00], 0xD202EF8D], [[0xf0, 0x00], 0x5565F342], [new Uint8Array(384), 0x88BAD147]]
  .forEach(([p, want]) => {
    const got = xyb.crc32(new Uint8Array(p))
    ok(got === want, `crc32(${p.length} 字节) = 0x${got.toString(16).toUpperCase()}（期望 0x${want.toString(16).toUpperCase()}）`)
  })

/* ---------------------------------------------------------- 2. 往返 */
console.log('\n2) 组帧 -> 解帧 往返')
{
  const payload = new Uint8Array(1152)
  for (let i = 0; i < payload.length; i++) payload[i] = (i * 7 + 3) & 0xFF
  const f = xyb.frame(xyb.CMD.BITMAP, 8, payload)
  ok(f.length === 5 + 1152 + 5, `帧长 ${f.length} = 5 + 1152 + 5`)
  ok(f[0] === 0x02 && f[f.length - 1] === 0x03, '首尾字节为 02 / 03')
  const p = xyb.parseFrames(f)
  ok(p.length === 1 && p[0].ok, '解帧 CRC 通过')
  ok(p[0].cmd === xyb.CMD.BITMAP && p[0].sub === 8, 'cmd/sub 还原正确')
  ok(Buffer.compare(Buffer.from(p[0].payload), Buffer.from(payload)) === 0, '载荷零损失')
}

/* ---------------------------------------------------------- 3. HELLO */
console.log('\n3) HELLO 帧：固定常量 + 校验字段非 CRC32')
{
  const H = new Uint8Array(xyb.HELLO_FRAME)
  ok(H.length === 14, 'HELLO 帧 14 字节')
  const inFrame = (H[9] | (H[10] << 8) | (H[11] << 16) | ((H[12] << 24) >>> 0)) >>> 0
  const calc = xyb.crc32(H.subarray(5, 9))
  ok(inFrame !== calc,
    `帧内校验 0x${inFrame.toString(16).toUpperCase()} != CRC32(payload) 0x${calc.toString(16).toUpperCase()}（确认非标准 CRC32）`)

  // 穷举整帧所有连续切片，确认无一命中
  let hits = 0
  for (let s = 0; s < H.length; s++) {
    for (let e = s + 1; e <= H.length; e++) {
      if (xyb.crc32(H.subarray(s, e)) === inFrame) hits++
    }
  }
  ok(hits === 0, `穷举全部 ${H.length * (H.length + 1) / 2} 种切片均无 CRC32 命中`)
  const parsed = xyb.parseFrames(H)
  ok(parsed.length === 1 && parsed[0].cmd === xyb.CMD.HELLO, 'HELLO 能被正确切出（cmd=0x18）')
}

/* ---------------------------------------------------------- 4. 主机抓包 */
console.log('\n4) 真实抓包 host-print-job.bin 逐帧校验')
if (!has('host-print-job.bin')) {
  console.log('  SKIP  文件不存在')
} else {
  const buf = read('host-print-job.bin')
  const frames = xyb.parseFrames(buf)
  const hello = frames.filter(f => f.cmd === xyb.CMD.HELLO)
  const other = frames.filter(f => f.cmd !== xyb.CMD.HELLO)
  ok(other.every(f => f.ok), `除 HELLO 外 ${other.filter(f => f.ok).length}/${other.length} 帧 CRC 通过`)

  // 独立复算：HELLO 的帧内校验字段确实不等于 CRC32
  const hv = Buffer.from(buf).indexOf(Buffer.from(xyb.HELLO_FRAME))
  if (hv >= 0) {
    const pl = buf.subarray(hv + 5, hv + 9)
    const inFrame = (buf[hv + 9] | (buf[hv + 10] << 8) | (buf[hv + 11] << 16) | ((buf[hv + 12] << 24) >>> 0)) >>> 0
    ok(inFrame !== xyb.crc32(pl), `${hello.length} 个 HELLO 帧的校验字段均非 CRC32（复现 3.1 节结论）`)
  }

  const covered = frames.reduce((n, f) => n + f.payload.length + 10, 0)
  ok(covered / buf.length > 0.95, `帧覆盖字节 ${(covered / buf.length * 100).toFixed(1)}%`)
  ok(frames[0].cmd === xyb.CMD.HELLO, '首帧是 HELLO')

  const cmds = frames.map(f => f.cmd)
  const starts = cmds.map((c, i) => c === xyb.CMD.START_PRINT ? i : -1).filter(i => i >= 0)
  const flushes = cmds.map((c, i) => c === xyb.CMD.FLUSH ? i : -1).filter(i => i >= 0)
  ok(starts.length > 0 && flushes.length > 0, `含 START_PRINT(${starts.length}) 与 FLUSH(${flushes.length})`)
  ok(flushes.every(f => starts.some(s => s < f)), '每个 FLUSH 之前都存在 START_PRINT')

  const bm = frames.filter(f => f.cmd === xyb.CMD.BITMAP)
  ok(bm.length > 0 && bm.every(f => f.payload.length % 48 === 0),
    `${bm.length} 个位图带，载荷均为 48 的整数倍`)
  const br = bm.map(f => f.payload.length / 48)
  ok(Math.max(...br) <= 30, `位图带最大 ${Math.max(...br)} 行（官方每带上限 30 行）`)

  // 还原分带策略
  const mode = {}, order = []
  cmds.forEach((c, i) => {
    if (c !== xyb.CMD.START_PRINT) return
    const g = []
    let j = i + 1
    while (j < cmds.length && cmds[j] === xyb.CMD.BITMAP) { g.push(frames[j].payload.length / 48); j++ }
    if (g.length) { const k = g.join('+'); if (!order.includes(k)) order.push(k); mode[k] = (mode[k] || 0) + 1 }
  })
  ok('30+8' in mode, `观察到官方把 38 行标签切成 30 + 8（出现 ${mode['30+8'] || 0} 次）`)
  ok('24' in mode, `观察到 24 行单带标签（出现 ${mode['24'] || 0} 次）`)
  console.log('         分带模式: ' + order.map(k => `${k} x${mode[k]}`).join('  '))

  // 连打结构
  let grp = 0
  for (let i = 0; i < cmds.length; i++) {
    if (cmds[i] !== xyb.CMD.START_PRINT) continue
    let j = i + 1, nf = 0
    while (j < cmds.length && (cmds[j] === xyb.CMD.BITMAP || cmds[j] === xyb.CMD.FLUSH)) {
      if (cmds[j] === xyb.CMD.FLUSH) nf++
      j++
    }
    if (nf > 1) { grp++; console.log(`         START_PRINT 后连续 ${nf} 组 [位图 + FLUSH]（一张标签一组）`) }
  }
  ok(grp > 0, `观察到 ${grp} 处「单 START_PRINT + 多组 [位图+FLUSH]」连打结构`)
}

/* ---------------------------------------------------------- 5. 设备应答 */
console.log('\n5) 真实设备应答 device-responses.bin')
if (!has('device-responses.bin')) {
  console.log('  SKIP  文件不存在')
} else {
  const buf = read('device-responses.bin')
  const frames = xyb.parseFrames(buf)
  ok(frames.every(f => f.ok), `${frames.length} 帧 CRC 全部通过`)

  const C = xyb.CMD
  const get = c => frames.filter(f => f.cmd === c + 1)
  const real = frames.filter(f => (f.cmd - 1) in { 0x18: 1, 0x06: 1, 0x10: 1, 0x0a: 1, 0x04: 1, 0x1f: 1, 0x0c: 1 })
  ok(real.length > 0, `真应答（cmd = 请求+1）共 ${real.length} 个`)

  const name = get(C.GET_NAME)
  ok(name.length > 0 && xyb.decodeAscii(name[0].payload) === 'XiangYinBao_X1', 'GET_NAME 应答 = XiangYinBao_X1')
  const bat = get(C.GET_BATTERY)
  ok(bat.length > 0 && bat[0].payload[0] <= 100, `GET_BATTERY 应答 = ${bat.length ? bat[0].payload[0] : -1}%（在 0~100 内）`)
  const sn = get(C.GET_SN)
  // 脱敏检查：必须是等长占位符，不能出现真实序列号
  ok(sn.length > 0 && sn.every(f => xyb.decodeAscii(f.payload) === '00000000000'),
    `序列号已脱敏为等长占位（${sn.length} 个 GET_SN 应答）`)
  ok(sn.length > 0 && /^\d{11}$/.test(xyb.decodeAscii(sn[0].payload)), 'GET_SN 应答为 11 位数字')
  const st = get(C.STATUS)
  ok(st.length > 0 && st[0].payload.length === 3,
    `STATUS 应答 3 字节 = ${st.length ? Array.from(st[0].payload).map(b => b.toString(16).padStart(2, '0').toUpperCase()).join(' ') : '-'}`)
  const sp = get(C.START_PRINT)
  ok(sp.length > 0 && sp[0].payload[0] === 0 && sp[0].payload[1] === 0, 'START_PRINT 应答 = 00 00')
  const he = frames.filter(f => f.cmd === C.HELLO)
  ok(he.length > 0 && he.every(f => f.ok),
    `设备侧 HELLO 应答 ${he.length} 帧，标准 CRC32 通过（与主机侧形成对照）`)
}

/* ---------------------------------------------------------- 6. 位图往返 */
console.log('\n6) 真实位图 -> 打印作业 -> 解析 往返')
if (!has('bitmap-38rows.bin')) {
  console.log('  SKIP  文件不存在')
} else {
  const img = read('bitmap-38rows.bin')
  const rows = img.length / 48
  ok(img.length === rows * 48, `位图 ${img.length} 字节 = ${rows} 行 x 48`)

  const buildJob = band => {
    const parts = [new Uint8Array(xyb.HELLO_FRAME), xyb.frame(xyb.CMD.START_PRINT, 7, [0x00])]
    let sub = 7
    const step = band * 48
    for (let off = 0; off < img.length; off += step) {
      sub++
      parts.push(xyb.frame(xyb.CMD.BITMAP, sub, img.subarray(off, Math.min(img.length, off + step))))
    }
    sub++
    parts.push(xyb.frame(xyb.CMD.FLUSH, sub, [0xf0, 0x00]))
    return xyb.concat(parts)
  }

  const check = (band, label) => {
    const parsed = xyb.parseFrames(buildJob(band))
    const bmf = parsed.filter(f => f.cmd === xyb.CMD.BITMAP)
    const rebuilt = Buffer.concat(bmf.map(f => Buffer.from(f.payload)))
    const nExpect = Math.ceil(rows / band)
    const nh = parsed.filter(f => f.cmd !== xyb.CMD.HELLO)
    ok(nh.every(f => f.ok) && bmf.length === nExpect && Buffer.compare(rebuilt, Buffer.from(img)) === 0,
      `band=${String(band).padStart(2)} 行 -> ${bmf.length} 带，CRC 全过，位图零损失${label || ''}`)
  }
  ;[24, 16, 12].forEach(b => check(b))

  // 用官方分带（30 行）也应零损失，且结果与抓包一致
  const parsed = xyb.parseFrames(buildJob(30))
  const bmf = parsed.filter(f => f.cmd === xyb.CMD.BITMAP)
  ok(bmf.length === 2 && bmf[0].payload.length / 48 === 30 && bmf[1].payload.length / 48 === 8
    && Buffer.compare(Buffer.concat(bmf.map(f => Buffer.from(f.payload))), Buffer.from(img)) === 0,
    'band=30 行 -> 30 + 8 两带，与官方抓包的分带完全一致')
  check(30)
}

console.log('\n' + (fail ? `❌ ${fail} 项失败` : '✅ 全部通过'))
process.exit(fail ? 1 : 0)
