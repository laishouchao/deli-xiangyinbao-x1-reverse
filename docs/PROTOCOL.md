# 得力「相印包 X1」私有蓝牙打印协议

> 本文档由**黑盒逆向**得到：抓取官方 App 的蓝牙 HCI snoop 日志，逐字节比对重建。
> 所有字节级结论都经过 CRC 与真实抓包双向验证，验证方法见 [`../tests/`](../tests/)。
>
> 逆向时间：2026-09

---

## 1. 设备识别

| 项 | 值 |
| --- | --- |
| 商品名 | 得力「相印包 X1」（Deli XiangYinBao X1） |
| BLE 广播名 | `XiangYinBao_X1`（配对后常带 MAC 后 4 位后缀，如 `XiangYinBao_X1_7B02`） |
| 协议内设备名 | `XiangYinBao_X1`（见 `GET_NAME`） |
| 官方 App 包名 | `com.feioou.print`（打印 SDK 类名前缀 `com.feioou.print.printutils`） |
| 打印宽度 | 384 点（48 mm 机芯，203 dpi） |
| 关键特征 | **不是 ESC/POS**，不走 TSPL/CPCL，是厂商私有帧 |

同厂 SDK 里还有 `HPRTX1PrintUtil` / `JrpPrintUtil` 等类，说明该 App 兼容多个代工厂机型，
但 **X1 走的正是本文档描述的私有帧**，而不是其中任何一个标准指令集。

---

## 2. 硬件通道

同一套**应用层字节流**跑在两条完全不同的物理通道上，字节序列一致：

### 2.1 BLE（推荐）

| 角色 | UUID |
| --- | --- |
| 主服务（ISSC 透传） | `49535343-FE7D-4AE5-8FA9-9FAFD205E455` |
| 写特征 | `49535343-8841-43F4-A8D4-ECBE34729BB3` |
| 通知特征（Notify） | `49535343-1E4D-4BD9-BA61-23C647249616` |

`49535343-...` 是 Microchip/ISSC 的经典透传服务 UUID，很多 BLE 串口模块沿用，
所以拿到一台新设备时**先试这个 UUID**，命中即用，不必枚举。

**2026-12 真机实测补充：固件同时暴露两套透传通道**（均跑同一字节流）：

| 通道 | 主服务 | 写特征 | 通知特征 |
| --- | --- | --- | --- |
| HPRT | `0000FF00-0000-1000-8000-00805F9B34FB` | `...FF02` | `...FF01` |
| ISSC | `49535343-FE7D-4AE5-8FA9-9FAFD205E455` | `...8841` | `...1E4D` |

反复连接/连打实测：**HPRT 通道更稳**（每次连接都是全新会话，HELLO ack = `00`）；
ISSC 通道在多次会话后可能进入 HELLO 无应答状态（重连或重启打印机可恢复）。
`python/xyb.py` 与 `js/xyb-ble-mp.js` 已实现自动探测、HPRT 优先。

### 2.2 经典蓝牙 SPP

标准串口 UUID `00001101-0000-1000-8000-00805F9B34FB`，RFCOMM 通道 **DLCI = 2**。
Windows 上先与打印机完成配对，系统会自动生成一个出站 COM 口。

### 2.3 写类型（**最隐蔽的坑**）

BLE 写入必须用 **Write Request（`response=True`）**，不能用 Write Command。

| 模式 | bleak | 微信小程序 | 设备行为 |
| --- | --- | --- | --- |
| Write Request | `response=True` | `writeType: "write"` | 链路层回 ACK，**发不进去会报错** |
| Write Command | `response=False` | `writeType: "writeNoResponse"` | 不等 ACK，**丢包无人知晓** |

实测：`writeNoResponse` 下查询帧（几十字节）**照样能收到应答**，但位图（每次上千字节）
会被静默丢弃。现象就是「查电量正常，一打印毫无反应」，极易误判成协议算错。

> 微信小程序还有一个衍生坑：`writeBLECharacteristicValue` 的写模式取决于
> 连接时缓存的 `properties.write / properties.writeNoResponse`。
> 如果保存设备 profile 时**漏存 `properties`**，下次从缓存恢复连接就会退化成
> `noResponse` —— 表现正是「第一次能查，之后全都打不出」。

---

## 3. 帧格式

```
 02  CC  SS  L0 L1  <payload[L]>  CRC0 CRC1 CRC2 CRC3  03
 │   │   │   └─┬─┘  └────┬────┘  └───────┬───────┘   └ 结束符
 │   │   │     │         │               └ CRC32(payload)，小端 32 位
 │   │   │     │         └ 载荷，L 字节
 │   │   │     └ 载荷长度，小端 16 位
 │   │   └ 序号（每帧 +1；HELLO 后从 1 重新计数）
 │   └ 命令字
 └ 起始符
```

- **CRC32** 就是标准 zlib CRC32（多项式 `0xEDB88320`，初值 `0xFFFFFFFF`，结果异或 `0xFFFFFFFF`）。
  Python 直接 `zlib.crc32(payload)`，JS 见 [`../js/xyb.js`](../js/xyb.js) 的查表实现。
- **帧长** = `5 + L + 5` 字节。
- 只有**载荷**参与 CRC，帧头帧尾不计入。

### 3.1 HELLO 帧：校验字段已破解（2026-12 更新）

HELLO 的校验字段是 **CRC32 以密钥 `0x35769521` 为初值**：

```
zlib.crc32(b"\x21\x95\x76\x35", 0x35769521) == 0x2144DF1C   # 与帧内 1C DF 44 21 完全一致
```

而载荷 `21 95 76 35` 本身就是这个密钥的小端 —— HELLO 实质是**密钥握手帧**：
主机发 `le32(new_key ^ 0x35769521)`，设备回 `00` 成功 / `01` 要求重发。
官方 App 发 `le32(0x35769521)`，即提议 `new_key = 0x35769521 ^ 0x35769521 = 0`，
**因此之后所有帧的 CRC 初值为 0 = 标准 CRC32**，与本文档全部抓包实测自洽
（`0x35769521` 密钥结论另见 [yhn666/xiangyinbao-x1-tool](https://github.com/yhn666/xiangyinbao-x1-tool)）。

```
02 18 00 04 00 21 95 76 35 1C DF 44 21 03
└──┬──┘ │  └────┬────┘ └────┬────┘ │  └┬─┘
 帧头   cmd=18  payload      校验字段  03
        sub=00  le32(密钥)   CRC32(payload, 密钥)
```

**实测补充（真机验证）**：

- **设备端严格校验 HELLO CRC**：初值算错（如误用 `0x355B2E21`）时设备**静默丢弃**、
  无任何应答 —— 症状是「查询指令正常、HELLO 无响应」。这是排查时的高频坑。
- 设备 HELLO 应答载荷：`00` = 新会话成功；`03` = 复用会话（未断电重连常见）。
  **两者都不影响后续指令**，不必硬校验载荷；链路活性建议用 GET_NAME 验证。
- 部分固件对同一连接内的重复 HELLO 保持沉默，同样不影响后续指令。

实现上既可以直接重放固定帧，也可以用带密钥的组帧（结果逐字节一致）：

```python
HELLO_FRAME = bytes.fromhex("0218000400219576351cdf442103")
# 等价于：frame(0x18, seq=0, payload=le32(0x35769521), crc_key=0x35769521)
```

---

## 4. 命令字

请求（主机 → 打印机）：

| cmd | 名称 | 请求载荷 | 设备真应答（cmd+1） |
| --- | --- | --- | --- |
| `0x18` | HELLO | 见上（固定帧） | ack：`00` 新会话 / `03` 复用会话 |
| `0x06` | GET_NAME | `00` | ASCII `XiangYinBao_X1` |
| `0x10` | GET_BATTERY | `00` | 1 字节电量百分比（`0x64` = 100%） |
| `0x0A` | GET_SN | `00` | ASCII 序列号 |
| `0x04` | STATUS | `00` | 3 字节状态，实测 `01 02 17` |
| `0x1F` | GET_INFO | `00` | 2 字节，实测 `B0 04` |
| `0x0C` | START_PRINT | `00` | `00 00` |
| `0x00` | BITMAP | `rows × 48` 字节 | — （无应答） |
| `0x1A` | FLUSH | `F0 00` | `00` |

STATUS 应答首字节的状态位（含义来自 [yhn666/xiangyinbao-x1-tool](https://github.com/yhn666/xiangyinbao-x1-tool) 实测）：

| bit | 含义 |
| --- | --- |
| `0x01` | 缺纸 |
| `0x02` | 打印头过热 |
| `0x04` | 电量低 |
| `0x08` | 开盖 |
| `0x10` | 电池异常 |

> 注意：实测抓包里 STATUS 应答为 `01 02 17`，此时打印功能完全正常——首字节并非
> 纯净的位标志（后 2 字节含义未解），判断"能否打印"建议以实际指令应答为准。

### 4.1 应答规律（重要）

设备对**每一个请求帧回两帧**：

1. **真应答**：`cmd = 请求 cmd + 1`，带实际数据
2. **回显**：`cmd = 请求 cmd`，`sub` / `len` / `payload` / CRC **与原请求逐字节相同**

实测序列（`captures/device-responses.bin`，已脱敏）：

```
[0x02 0x07 0x01 0x0e 0x00 "XiangYinBao_X1" ...]   真应答 GET_NAME
[0x02 0x06 0x01 0x01 0x00 0x00 ...]               回显原请求
```

所以解析应答时**不能**只匹配 `cmd+1`，否则会把回显当成未知帧。
[`../js/xyb.js`](../js/xyb.js) 的 `parseFrames()` 不做命令过滤，全部返回，由调用方判断。

- `START_PRINT` 的真应答是 `cmd = 0x0D`，载荷 `00 00`。
- `BITMAP` **无任何应答**，不要等。
- `FLUSH` 之后设备才开始走纸，打印期间不要插入其他请求帧。

---

## 5. 一次打印的完整节奏

与官方 App 逐字节一致（见 `captures/host-print-job.bin`）：

```
HELLO                                   # 固定 14 字节
GET_NAME  → GET_BATTERY → GET_SN → STATUS → GET_NAME → GET_INFO
                                        # 6 次轮询，sub 从 1 递增到 6
START_PRINT   (sub = 7)
BITMAP 带 #1  (sub = 8)
BITMAP 带 #2  (sub = 9)
...                                     # 整张标签按 24 行/带切分
FLUSH         (sub = N)                 # 一页只发一次
```

要点：

- **`FLUSH` 一页只发一次**。分多张标签连打时，是
  `START_PRINT` + 多组 `[位图带… + FLUSH]`，**不是**每组都重发 `START_PRINT`。
- `sub` 自 HELLO 后从 1 开始递增（`& 0xFF` 回绕），**跨多张标签连续累加不重置**
  （实测一段连打里从 `sub=1` 一直递增到 `sub=53`）。
- 分带策略由**主机侧自由决定**，协议本身不约束。

### 5.1 官方 App 的分带策略（实测）

抓包样本里可以还原出官方真实的分带方式：

| 标签高度 | 官方分带 | 出现次数 |
| --- | --- | --- |
| 38 行 | **30 + 8** | 3 |
| 24 行 | **24**（单带） | 1 |

即 **每带上限 30 行**（30 × 48 = 1440 字节），不足一整个带就作为最后一带。
38 行 = 30 + 8，24 行 < 30 所以单带 —— 与实测完全吻合。

```
[ 8] START_PRINT  sub=7
[ 9] BITMAP       sub=8    rows=30
[10] BITMAP       sub=9    rows=8      <- 剩余 8 行
[11] FLUSH        sub=10
```

连打 23 张的场景（样本中实测）：

```
[26] START_PRINT  sub=7
[27] BITMAP       sub=8     rows=24    ┐
[28] FLUSH        sub=9                │ 第 1 张
[29] BITMAP       sub=10    rows=24    ┐
[30] FLUSH        sub=11               │ 第 2 张
...                                    （共 23 组）
```

**实现建议**：本项目默认用 **24 行/带**（比官方的 30 更保守）。
调大能减少帧数、稍快一点；调小只会变慢，不会出错 —— 所以
「打不全就把 `--band` 调小到 16 / 12」是一条永远安全的排查路径。

> 早期版本的文档写"默认 24 行/带，与官方一致"是不准确的：24 是**我们选的保守值**，
> 官方的上限是 30。两值都能打出完整标签，因为分带宽度对设备而言是透明的 ——
> 设备只负责把收到的位图带按顺序拼起来，`FLUSH` 时才走纸。

---

## 6. 位图格式

| 项 | 值 |
| --- | --- |
| 宽度 | **384 点** = 48 字节/行 |
| 位序 | MSB 在前（bit7 = 最左边一点） |
| 极性 | **1 = 黑，0 = 白** |
| 行数 | 任意，但按带下发 |

即每行 48 字节，第 `y` 行第 `x` 点（`x` 从 0 计）落在：

```
byte = y * 48 + (x >> 3)
mask = 0x80 >> (x & 7)
```

PIL 的 `mode '1'` 图像正好相反（1 = 白），所以从 PIL 取字节后需要 `b ^ 0xFF` 取反，
见 [`../python/xyb_pc.py`](../python/xyb_pc.py) 的 `render_label()`。

### 6.1 不用打印机字库

X1 没有可用的中文字库接口（至少未观察到任何文本命令）。正确做法是
**整张标签在离屏 Canvas / PIL 里画好**（中文、二维码、排版全部栅格化），
再按上面的格式转 1 bit 位图下发。这样字体、排版完全自主可控。

---

## 7. 配对二维码

打印机开机后**连按两下电源键**，会自己打出一张自检标签，上面是配对二维码：

```
https://xyb2.delicloud.com/?00:15:83:XX:XX:XX?XiangYinBao_X1_XXXX
└────────┬───────────┘ └──────┬───────┘ └────────┬────────┘
      固定前缀          蓝牙 MAC（冒号分隔）    设备名（后缀=MAC 后 4 位）
```

- 分隔符 `?` 是固定的，两个都是。
- 解析要**兼容大小写、`:` / `-` / 无分隔**三种 MAC 写法；设备名缺失时按
  `XiangYinBao_X1_<MAC后4位>` 兜底。
- 域名 `delicloud.com` 是得力官方云服务域名，**本协议不需要联网**，该 URL 仅作信息载体。

---

## 8. 逆向方法（可复现）

```bash
# 1. 手机开发者选项打开「蓝牙 HCI 监听日志」
# 2. 用官方 App 打印几张标签（覆盖查询 / 单张 / 多张连打）
# 3. 取出日志
adb pull /data/misc/bluetooth/logs/BT_HCI_*.cfa.curf

# 4. 解出应用层字节流
python tools/extract_stream.py dump.cfa        # -> host.bin / dev.bin

# 5. 逐帧解码并校验
python tools/xyb_proto.py host.bin

# 6. 双向验证
python tests/test_protocol.py                  # CRC 往返 + 抓包逐帧校验
```

`host.bin` 是主机发出的全部字节，`dev.bin` 是设备回的。两者都是**纯应用层**，
RFCOMM/L2CAP 头已剥掉，可以直接当协议流分析。

### 8.1 解析 RFCOMM 时的两个坑

从 btsnoop 里切 RFCOMM 帧时，这两点漏掉任何一个，字节流就会整体错位 1 字节，CRC 全部对不上：

1. **UIH 帧 `Control = 0xFF`（P/F 位置 1）时，长度字段后面还有 1 个 credit 字节**，
   帧头是 **5 字节**而不是 4 字节。
2. **帧尾的 FCS 不计入数据**，跳帧时要 `+1`。

见 [`../tools/extract_stream.py`](../tools/extract_stream.py)。

### 8.2 其它实用技巧

- **HCI snoop 抓不到就用 Frida hook。** 若 App 走的是 native 层或做过混淆，
  在 `BluetoothGatt.writeCharacteristic` / `BluetoothSocket.getOutputStream().write`
  上挂钩子最稳，见 [`../frida/`](../frida/)。
- **先用小包验证通道。** 查询帧（几字节）如果都不通，一定是通道或写类型问题，
  不是协议算错 —— 别急着改 CRC。
- **CRC 是最好的自检。** 只要解出的帧 CRC 全过，就说明帧边界猜对了，
  这比"看起来像"可靠得多。

---

## 9. 未解 / 待验证

| 项 | 状态 |
| --- | --- |
| 主机 HELLO 的校验字段 `1C DF 44 21` 算法 | ✅ **已破解**（2026-12）：CRC32 初值 = 密钥 `0x35769521`，见 3.1 节 |
| HELLO 载荷 `21 95 76 35` 语义 | ✅ **已解**：即密钥 `0x35769521` 本身（le32），HELLO = 密钥握手，提议新密钥 0 |
| STATUS 应答 3 字节 `01 02 17` 各位含义 | 首字节部分可解（见 4 节状态位表），后 2 字节未解 |
| GET_INFO 应答 2 字节 `B0 04` | 未解（疑似固件版本，`0x04B0` = 1200） |
| 走纸 / 定位 / 蜂鸣等控制指令 | 未发现，可能不存在 |
| 高标签（>552 行）实测 | 已能下发，未在真机核验出纸完整性 |
| ISSC 通道多次会话后 HELLO 无应答 | 现象已确认（重连恢复）；建议优先走 HPRT 通道，见 2.1 节 |

欢迎提 PR 补充。

---

## 10. 参考

- 抓包样本：[`../captures/`](../captures/)（已脱敏）
- Python 参考实现：[`../python/xyb_pc.py`](../python/xyb_pc.py)（SPP/BLE 手工通道）
- Python 一体化 CLI：[`../python/xyb.py`](../python/xyb.py)（自动扫描/通道探测/真机验证版）
- JS 参考实现：[`../js/xyb.js`](../js/xyb.js)；小程序适配层：[`../js/xyb-ble-mp.js`](../js/xyb-ble-mp.js)（见 [MINI-PROGRAM.md](MINI-PROGRAM.md)）
- 协议回归测试：[`../tests/test_protocol.py`](../tests/test_protocol.py)（Python）/ [`../js/test-protocol.js`](../js/test-protocol.js)（Node）
