/**
 * 微信小程序 BLE 适配层 —— 得力「相印宝 X1」
 * ---------------------------------------------------------------------------
 * 依赖 wx.* 蓝牙 API 与 xyb-protocol.js。真机实测要点全部内置：
 *
 * 1. 【最重要】写入必须用 Write Request：writeType: 'write'。
 *    用 'writeNoResponse' 时查询帧能通、位图被静默丢弃（现象：查电量正常，
 *    一打印毫无反应）。连接时务必保存 characteristics 的 properties。
 * 2. 通道自动探测：设备同时暴露 HPRT(ff00) 与 ISSC(49535343) 两套透传服务。
 *    实测 ISSC 在多次会话后 HELLO 会卡死（ack=03 且逐渐无响应），
 *    HPRT 每次都是全新会话（ack=00），因此 **HPRT 优先**。
 * 3. HELLO 应答载荷 00（新会话）或 03（复用会话）都属正常，不校验；
 *    链路活性用 GET_NAME 验证。
 * 4. 设备对每个请求回两帧：真应答(cmd+1) + 回显(原 cmd)。解析时跳过回显。
 * 5. BITMAP 帧无应答，不要等待。
 *
 * 使用示例：
 *   const printer = new XYBPrinter()
 *   await printer.scan()            // 返回设备列表
 *   await printer.connect(deviceId) // 自动探测通道 + 握手
 *   const info = await printer.query()        // {name,battery,sn,status}
 *   await printer.printBitmap(bitmap, rows)   // bitmap 来自 render-label.js
 *   await printer.disconnect()
 */
const P = require('./xyb-protocol.js')

const HPRT_SERVICE = '0000FF00-0000-1000-8000-00805F9B34FB'
const HPRT_WRITE = '0000FF02-0000-1000-8000-00805F9B34FB'
const HPRT_NOTIFY = '0000FF01-0000-1000-8000-00805F9B34FB'
const ISSC_SERVICE = '49535343-FE7D-4AE5-8FA9-9FAFD205E455'
const ISSC_WRITE = '49535343-8841-43F4-A8D4-ECBE34729BB3'
const ISSC_NOTIFY = '49535343-1E4D-4BD9-BA61-23C647249616'

function u8ToAb (u8) { return u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength) }

class XYBPrinter {
  constructor (opts) {
    this.opts = opts || {}
    this.deviceId = null
    this.channel = null       // 'HPRT' | 'ISSC'
    this.writeUuid = null
    this.notifyUuid = null
    this.rx = []              // 累积字节流
    this.pending = []         // 等待中的 {cmd, resolve, timer}
    this.seq = 0
    this.connected = false
  }

  /* ---------------- 扫描 ---------------- */

  scan (timeout = 6000) {
    return new Promise((resolve, reject) => {
      wx.openBluetoothAdapter({
        success: () => {
          wx.startBluetoothDevicesDiscovery({
            allowDuplicatesKey: false,
            interval: 200,
            success: () => {
              setTimeout(() => {
                wx.getBluetoothDevices({
                  success: r => {
                    const list = r.devices
                      .filter(d => /xiangyinbao/i.test(d.name || '') || /^00:15:83/i.test(d.deviceId))
                      .map(d => ({ deviceId: d.deviceId, name: d.name, rssi: d.RSSI }))
                    wx.stopBluetoothDevicesDiscovery({ complete: () => resolve(list) })
                  },
                  fail: reject
                })
              }, timeout)
            },
            fail: reject
          })
        },
        fail: e => reject(new Error('蓝牙适配器打开失败: ' + e.errMsg))
      })
    })
  }

  /* ---------------- 连接 ---------------- */

  connect (deviceId) {
    return new Promise((resolve, reject) => {
      this.deviceId = deviceId
      wx.createBLEConnection({
        deviceId,
        timeout: 10000,
        success: () => this._discover(resolve, reject),
        fail: e => reject(new Error('连接失败: ' + e.errMsg))
      })
    })
  }

  _discover (resolve, reject) {
    wx.getBLEDeviceServices({
      deviceId: this.deviceId,
      success: r => {
        const uuids = r.services.map(s => s.uuid.toUpperCase())
        if (uuids.includes(HPRT_SERVICE)) {
          this.channel = 'HPRT'
          this.writeUuid = HPRT_WRITE
          this.notifyUuid = HPRT_NOTIFY
        } else if (uuids.includes(ISSC_SERVICE)) {
          this.channel = 'ISSC'
          this.writeUuid = ISSC_WRITE
          this.notifyUuid = ISSC_NOTIFY
        } else {
          reject(new Error('未找到透传服务: ' + uuids.join(',')))
          return
        }
        wx.getBLEDeviceCharacteristics({
          deviceId: this.deviceId,
          serviceId: this.channel === 'HPRT' ? HPRT_SERVICE : ISSC_SERVICE,
          success: c => {
            const notify = c.characteristics.find(x => x.uuid.toUpperCase() === this.notifyUuid)
            const write = c.characteristics.find(x => x.uuid.toUpperCase() === this.writeUuid)
            if (!notify || !write || !write.properties.write) {
              reject(new Error('特征不匹配（write 特征缺失？保存并检查 properties）'))
              return
            }
            wx.notifyBLECharacteristicValueChange({
              deviceId: this.deviceId,
              serviceId: this.channel === 'HPRT' ? HPRT_SERVICE : ISSC_SERVICE,
              characteristicId: this.notifyUuid,
              state: true,
              success: () => {
                this._bindListener()
                setTimeout(() => this._handshake(resolve, reject), 500) // 订阅后稳定延时
              },
              fail: e => reject(new Error('订阅通知失败: ' + e.errMsg))
            })
          },
          fail: e => reject(new Error('获取特征失败: ' + e.errMsg))
        })
      },
      fail: e => reject(new Error('获取服务失败: ' + e.errMsg))
    })
  }

  _bindListener () {
    wx.onBLECharacteristicValueChange(r => {
      const u8 = new Uint8Array(r.value)
      for (const b of u8) this.rx.push(b)
      this._drain()
    })
  }

  _drain () {
    // 从累积流中切完整帧并分发
    for (;;) {
      const buf = new Uint8Array(this.rx)
      const { frames, rest } = P.parseStream(buf)
      this.rx = Array.from(rest)
      if (!frames.length) return
      for (const f of frames) this._dispatch(f)
    }
  }

  _dispatch (f) {
    // 命中等待中的请求（真应答 = 请求 cmd + 1）
    const idx = this.pending.findIndex(p => f.cmd === (p.cmd + 1) & 0xFF)
    if (idx >= 0) {
      const p = this.pending.splice(idx, 1)[0]
      clearTimeout(p.timer)
      p.resolve(f)
    }
    // 回显帧与无关帧静默丢弃
  }

  /* ---------------- 收发 ---------------- */

  _write (u8) {
    return new Promise((resolve, reject) => {
      wx.writeBLECharacteristicValue({
        deviceId: this.deviceId,
        serviceId: this.channel === 'HPRT' ? HPRT_SERVICE : ISSC_SERVICE,
        characteristicId: this.writeUuid,
        value: u8ToAb(u8),
        writeType: 'write',   // ★ 必须 Write Request，否则位图被静默丢弃
        success: resolve,
        fail: e => reject(new Error('写入失败: ' + e.errMsg))
      })
    })
  }

  /**
   * 发送一帧并等待真应答。timeout<=0 表示不等（BITMAP 用）。
   */
  async request (cmd, payload, timeout = 3000) {
    this.seq = (this.seq + 1) & 0x7F
    const f = P.frame(cmd, this.seq, payload)
    await this._write(f)
    if (timeout <= 0) return null
    return new Promise((resolve, reject) => {
      const p = { cmd, resolve, timer: null }
      p.timer = setTimeout(() => {
        const i = this.pending.indexOf(p)
        if (i >= 0) this.pending.splice(i, 1)
        resolve(null) // 超时返回 null，由调用方决定是否致命
      }, timeout)
      this.pending.push(p)
    })
  }

  /* ---------------- 握手 / 查询 ---------------- */

  async _handshake (resolve, reject) {
    try {
      await this._write(P.HELLO_FRAME)
      await this._sleep(1200)
      // HELLO 应答（00/03）不作硬校验，用 GET_NAME 验证链路
      const name = await this.request(P.CMD.GET_NAME, [0x00], 3000)
      if (!name) throw new Error('握手失败：设备无应答（检查手机 App 是否占用 / 是否休眠）')
      this.connected = true
      resolve(this)
    } catch (e) {
      reject(e)
    }
  }

  async query () {
    const name = await this.request(P.CMD.GET_NAME, [0x00])
    const battery = await this.request(P.CMD.GET_BATTERY, [0x00])
    const sn = await this.request(P.CMD.GET_SN, [0x00])
    const status = await this.request(P.CMD.STATUS, [0x00])
    const flags = status ? Object.keys(P.STATUS_BITS)
      .filter(bit => status.payload[0] & bit)
      .map(bit => P.STATUS_BITS[bit]) : []
    return {
      name: name ? P.decodeAscii(name.payload) : null,
      battery: battery ? battery.payload[0] : null,
      sn: sn ? P.decodeAscii(sn.payload) : null,
      status: status ? status.payload : null,
      statusFlags: flags
    }
  }

  /* ---------------- 打印 ---------------- */

  /**
   * 打印一页。
   * @param {Uint8Array} bitmap rows*48 字节（来自 render-label.js 的 packBitmap）
   * @param {number} rows 行数
   * @param {function} onProgress 可选进度回调 (sent, total)
   * @param {object} opts 可选 { bandRows=30, feedDots=240 }；出纸卡顿就调小 bandRows
   */
  async printBitmap (bitmap, rows, onProgress, opts) {
    if (!this.connected) throw new Error('未连接')
    const o = opts || {}
    const { frames } = P.buildPrintJob(bitmap, rows, {
      seqStart: (this.seq + 1) & 0x7F,
      bandRows: o.bandRows,
      feedDots: o.feedDots
    })
    const total = frames.length
    for (let i = 0; i < total; i++) {
      const f = frames[i]
      // START_PRINT / FEED 等真应答；BITMAP 无应答不等
      const needAck = (f[1] === P.CMD.START_PRINT || f[1] === P.CMD.FEED)
      if (needAck) {
        this.seq = (this.seq + 1) & 0x7F
        // 已组好的帧自带 seq；直接写入并等待
        await this._write(f)
        const r = await new Promise(resolve => {
          const p = { cmd: f[1], resolve, timer: null }
          p.timer = setTimeout(() => {
            const j = this.pending.indexOf(p)
            if (j >= 0) this.pending.splice(j, 1)
            resolve(null)
          }, 3000)
          this.pending.push(p)
        })
        if (f[1] === P.CMD.START_PRINT && r && r.payload[0] !== 0x00) {
          throw new Error('START_PRINT 被拒绝: ' + Array.from(r.payload).map(x => x.toString(16)).join(' '))
        }
      } else {
        await this._write(f)
        await this._sleep(15) // 写入节流：每帧 20ms 左右最稳
      }
      if (onProgress) onProgress(i + 1, total)
    }
  }

  /* ---------------- 断开 ---------------- */

  disconnect () {
    this.connected = false
    this.pending.forEach(p => clearTimeout(p.timer))
    this.pending = []
    if (!this.deviceId) return Promise.resolve()
    return new Promise(resolve => {
      wx.closeBLEConnection({ deviceId: this.deviceId, complete: () => {
        wx.closeBluetoothAdapter({ complete: resolve })
      } })
    })
  }

  _sleep (ms) { return new Promise(r => setTimeout(r, ms)) }
}

module.exports = XYBPrinter
