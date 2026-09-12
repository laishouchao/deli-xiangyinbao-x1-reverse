# Frida 钩子脚本

当 HCI snoop 日志抓不全（App 走 native 层、日志被截断、或需要确认「App 到底用了哪个类」）时，
用这些脚本直接从进程里把数据抠出来。

```bash
# 1. 手机准备
adb push frida-server /data/local/tmp/
adb shell "su -c 'chmod 755 /data/local/tmp/frida-server && /data/local/tmp/frida-server &'"

# 2. 列出目标进程
frida-ps -U | grep -i -E "feioou|deli|print"

# 3. 挂脚本（启动即挂，抓 App 冷启动时的连接过程）
frida -U -f com.feioou.print -l hook-ble.js --no-pause

# 或挂到已在运行的进程（热挂，抓打印动作）
frida -U -n com.feioou.print -l hook-ble.js
```

## 脚本说明

| 脚本 | 作用 |
| --- | --- |
| `hook-ble.js` | **主力**。同时覆盖 BLE 与 SPP：写特征值、读、通知开关、服务发现、MTU 协商、连接/断开，以及 `OutputStream.write`（经典蓝牙串口）。输出十六进制 + ASCII 双视图 |
| `hook-spp.js` | 只针对经典蓝牙 SPP 的最小钩子。`hook-ble.js` 已包含其功能，保留作为精简参考 |

## hook-ble.js 输出长什么样

```
[CONNECT-GATT] addr=AA:BB:CC:DD:EE:FF name=XiangYinBao_X1_XXXX transport=2
[DISCOVER]
[MTU-REQ] 247
[NOTIFY-ENABLE] chr=49535343-1e4d-4bd9-ba61-23c647249616 enable=true
[WRITE] svc=49535343-fe7d-4ae5-8fa9-9fafd205e455 chr=49535343-8841-43f4-a8d4-ecbe34729bb3 len=14 v3 writeType=2
[HEX] 02 18 00 04 00 21 95 76 35 1c df 44 21 03
[TXT] ......!.v5.D!.
```

**重点看 `writeType=` 这个字段**：`2` 是 `WRITE_TYPE_DEFAULT`（Write Request，会等 ACK），
`1` 是 `WRITE_TYPE_NO_RESPONSE`（Write Command，丢了没人知道）。
排查「能查设备但打不出字」时，第一眼就该看它 —— 详见
[`../docs/PROTOCOL.md`](../docs/PROTOCOL.md) 第 2.3 节。

## 关键技巧

1. **`Java.perform` 里每个 hook 都包一层 `safe()`。** 不同 Android 版本上
   `BluetoothGatt` 的方法重载数量不同，某一个 hook 失败不该让整组钩子挂掉。
2. **用 `overload(...)` 精确指定签名。** `writeCharacteristic` 有两个常用重载
   （传 Characteristic 本身，vs 传 `byte[]` + writeType），不指定会报
   `Error: has more than one overload`。要抓 writeType 就必须挂第二个。
3. **`getService().getUuid()` 可能抛异常**（Android 13+ 权限收紧），
   所以取服务 UUID 要 try/catch 独立处理。
4. **优先 `-f` 启动挂载。** App 冷启动时才会走服务发现和 MTU 协商，
   错过后这些关键日志就没了。

## 抓不到怎么办

- `Java.perform` 完全没输出 → App 有反调试，或 frida-server 没跑起来
- 只有部分 hook 生效 → 大概率是重载签名对不上，看 `[HOOK-ERR]` 输出
- 数据全在 native 层 → 需要 hook `libbluetooth.so` 的 `send`/`write`，
  或干脆回到 HCI snoop 方案（链路层一定看得到）
