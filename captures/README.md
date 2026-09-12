# 抓包样本说明

本目录是**真实设备抓包**，已脱敏，可直接用于验证协议实现。
所有文件都是**纯应用层字节流**（RFCOMM/L2CAP 头已剥离），可以当协议流直接解析。

| 文件 | 大小 | 内容 |
| --- | --- | --- |
| `host-print-job.bin` | 38596 B | **主机 → 打印机**的完整字节流，104 帧，覆盖查询 / 单张 / 连打 23 张 / 38 行多带等场景 |
| `device-responses.bin` | 1896 B | **打印机 → 主机**的应答流，108 帧，含各类查询的应答与回显 |
| `bitmap-38rows.bin` | 1824 B | 一张 38 行标签的 1 bit 位图（= 38 × 48 字节） |
| `bitmap-552rows.bin` | 26496 B | 一张 552 行长标签的位图（= 552 × 48 字节） |

## 脱敏说明

- **设备序列号**：`device-responses.bin` 中的原始序列号已替换为等长占位 `00000000000`，
  并**重算了该帧的 CRC32**，因此帧结构与校验依然完全有效（用
  [`../tools/sanitize_capture.py`](../tools/sanitize_capture.py) 生成）。
- **蓝牙 MAC 地址**：只出现在 RFCOMM/L2CAP 层，已被剥离，不在本目录任何文件中。
- 设备名 `XiangYinBao_X1` 是型号名，非唯一标识，予以保留。
- 位图文件不含任何隐私信息（内容是标签点阵）。

验证脱敏形态（占位符出现的帧数）：

```bash
grep -c "00000000000" captures/device-responses.bin
```

`tests/test_protocol.py` 会断言所有 `GET_SN` 应答**都等于**这个等长占位符，
所以样本一旦被换成真实抓包，测试会立刻失败并提醒你重新脱敏。

## 用这些样本能验证什么

```bash
python tests/test_protocol.py
```

会做这些断言（**不需要打印机**）：

1. `host-print-job.bin` 中除 HELLO 外的 **98/98 帧 CRC 全部通过**，帧覆盖字节 100%
2. 6 个 HELLO 帧的校验字段**均不是** CRC32（复现协议文档 3.1 节结论）
3. 还原出官方的分带策略：38 行标签切成 **30 + 8**，24 行标签单带
4. 还原出连打结构：`START_PRINT` 后连续 **23 组** `[位图 + FLUSH]`
5. `device-responses.bin` 的 **108 帧 CRC 全部通过**，并解码出设备名 / 电量 / 序列号 / 状态
6. 区分**真应答**（`cmd = 请求+1`，39 个）与**回显**（`cmd = 请求`，69 个）
7. 用真实位图重建打印作业再解析回来，**字节级零损失**（band = 12/16/24/30 四种）

## 自己重新抓包

```bash
# 手机开发者选项打开「蓝牙 HCI 监听日志」，用官方 App 打印几张标签
adb pull /data/misc/bluetooth/logs/BT_HCI_*.cfa.curf

python ../tools/extract_stream.py dump.cfa      # -> host.bin / dev.bin
python ../tools/xyb_proto.py host.bin           # 逐帧解码

# 若要入库分享，先脱敏
python ../tools/sanitize_capture.py dev.bin dev.clean.bin "<你的序列号>=00000000000"
```
