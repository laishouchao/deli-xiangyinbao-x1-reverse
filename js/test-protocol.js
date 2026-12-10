const P = require('./xyb-protocol.js')
const assert = require('assert')

// 1. HELLO 帧必须与真机验证过的字节完全一致（现在由 frame() + 密钥计算得出）
const helloHex = Buffer.from(P.HELLO_FRAME).toString('hex')
assert.strictEqual(helloHex, '0218000400219576351cdf442103', helloHex)
console.log('HELLO frame ok:', helloHex)

// 1b. HELLO CRC 密钥交叉验证：zlib.crc32(payload, 0x35769521) = 0x2144DF1C
const helloPayload = new Uint8Array([0x21, 0x95, 0x76, 0x35])
assert.strictEqual(P.crc32(helloPayload, P.HELLO_CRC_KEY), 0x2144DF1C)
console.log('HELLO CRC key 0x35769521 verified')

// 2. 设备 HELLO 应答解析
const probe = Buffer.from('0218000100008def02d203', 'hex')
const r1 = P.parseStream(probe)
assert.strictEqual(r1.frames.length, 1)
assert.strictEqual(r1.frames[0].cmd, 0x18)
console.log('device hello-ack parse ok')

// 3. 真机抓到的应答流：真应答 + 回显连在一个包里
const real = Buffer.from('0207010e005869616e6759696e42616f5f5831ab29e6c5030206010100008def02d203', 'hex')
const r2 = P.parseStream(real)
assert.strictEqual(r2.frames.length, 2)
assert.strictEqual(r2.frames[0].cmd, 0x07)
assert.strictEqual(P.decodeAscii(r2.frames[0].payload), 'XiangYinBao_X1')
assert.strictEqual(r2.frames[1].cmd, 0x06, 'echo frame')
console.log('real-device response parse ok (name + echo)')

// 4. CRC 交叉校验
const payload = r2.frames[0].payload
const crcIn = real.readUInt32LE(5 + payload.length)
assert.strictEqual(P.crc32(payload), crcIn >>> 0)
console.log('CRC32 cross-check ok')

// 5. 打印任务组包：153 行 -> START_PRINT + 6 个位图带 + FEED
const rows = 153
const bitmap = new Uint8Array(rows * 48)
const job = P.buildPrintJob(bitmap, rows)
assert.strictEqual(job.frames.length, 1 + 6 + 1)
assert.strictEqual(job.frames[0][1], 0x0C)
assert.strictEqual(job.frames[1][1], 0x00)
assert.strictEqual(job.frames[1].length, 5 + 30 * 48 + 5)
assert.strictEqual(job.frames[6].length, 5 + 3 * 48 + 5)
assert.strictEqual(job.frames[7][1], 0x1A)
console.log('print job framing ok (153 rows -> 8 frames)')

console.log('ALL PROTOCOL TESTS PASSED')
