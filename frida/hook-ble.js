'use strict';

const MAXDUMP = 4096;

function toHex(jsBytes) {
  let s = '';
  const n = Math.min(jsBytes.length, MAXDUMP);
  for (let i = 0; i < n; i++) {
    let h = (jsBytes[i] & 0xff).toString(16);
    if (h.length < 2) h = '0' + h;
    s += h + ' ';
  }
  return s.trim() + (jsBytes.length > MAXDUMP ? ' ...(+' + (jsBytes.length - MAXDUMP) + ')' : '');
}

function toAscii(jsBytes) {
  let s = '';
  const n = Math.min(jsBytes.length, MAXDUMP);
  for (let i = 0; i < n; i++) {
    const b = jsBytes[i] & 0xff;
    s += (b >= 32 && b < 127) ? String.fromCharCode(b) : '.';
  }
  return s;
}

function jbytes(arr) {
  try {
    return Java.array('byte', arr);
  } catch (e) {
    return [];
  }
}

function owner(v) {
  try {
    return v.$className;
  } catch (e) {
    try {
      return v.getClass().getName();
    } catch (e2) {
      return '?';
    }
  }
}

function chrInfo(c) {
  const uuid = c.getUuid().toString();
  let svc = '?';
  try {
    svc = c.getService().getUuid().toString();
  } catch (e) {}
  return { uuid: uuid, svc: svc };
}

function payload(uuid, svc, b, extra) {
  console.log('[WRITE] svc=' + svc + ' chr=' + uuid + ' len=' + b.length + (extra ? ' ' + extra : ''));
  console.log('[HEX] ' + toHex(b));
  console.log('[TXT] ' + toAscii(b));
}

function safe(fn) {
  try {
    fn();
  } catch (e) {
    console.log('[HOOK-ERR] ' + e);
  }
}

Java.perform(function () {
  safe(function () {
    const G = Java.use('android.bluetooth.BluetoothGatt');

    G.writeCharacteristic.overload('android.bluetooth.BluetoothGattCharacteristic').implementation = function (c) {
      let b = [];
      try {
        const v = c.getValue();
        b = v ? jbytes(v) : [];
      } catch (e) {}
      const i = chrInfo(c);
      payload(i.uuid, i.svc, b, 'v1');
      return this.writeCharacteristic(c);
    };

    G.writeCharacteristic.overload('android.bluetooth.BluetoothGattCharacteristic', '[B', 'int').implementation = function (c, v, wt) {
      const b = v ? jbytes(v) : [];
      const i = chrInfo(c);
      payload(i.uuid, i.svc, b, 'v3 writeType=' + wt);
      return this.writeCharacteristic(c, v, wt);
    };

    G.readCharacteristic.implementation = function (c) {
      const i = chrInfo(c);
      console.log('[READ] chr=' + i.uuid);
      return this.readCharacteristic(c);
    };

    G.setCharacteristicNotification.implementation = function (c, en) {
      console.log('[NOTIFY-ENABLE] chr=' + c.getUuid().toString() + ' enable=' + en);
      return this.setCharacteristicNotification(c, en);
    };

    G.discoverServices.implementation = function () {
      console.log('[DISCOVER]');
      return this.discoverServices();
    };

    G.requestMtu.implementation = function (m) {
      console.log('[MTU-REQ] ' + m);
      return this.requestMtu(m);
    };

    G.connect.overload('boolean', 'android.bluetooth.BluetoothGattCallback', 'android.os.Handler').implementation = function (a, cb, h) {
      console.log('[CONNECT] auto=' + a + ' cb=' + owner(cb));
      return this.connect(a, cb, h);
    };

    G.disconnect.implementation = function () {
      console.log('[DISCONNECT]');
      return this.disconnect();
    };
  });

  safe(function () {
    const D = Java.use('android.bluetooth.BluetoothDevice');
    D.connectGatt.overload('android.content.Context', 'boolean', 'android.bluetooth.BluetoothGattCallback').implementation = function (ctx, ac, cb) {
      console.log('[CONNECT-GATT] addr=' + this.getAddress() + ' name=' + this.getName() + ' auto=' + ac);
      return this.connectGatt(ctx, ac, cb);
    };
    D.connectGatt.overload('android.content.Context', 'boolean', 'android.bluetooth.BluetoothGattCallback', 'int').implementation = function (ctx, ac, cb, tp) {
      console.log('[CONNECT-GATT] addr=' + this.getAddress() + ' name=' + this.getName() + ' transport=' + tp);
      return this.connectGatt(ctx, ac, cb, tp);
    };
  });

  // classic SPP / generic streams, only from bluetooth objects
  safe(function () {
    const OS = Java.use('java.io.OutputStream');
    OS.write.overload('[B', 'int', 'int').implementation = function (buf, off, len) {
      const cls = owner(this);
      if (cls.toLowerCase().indexOf('bluetooth') >= 0) {
        const b = jbytes(buf).slice(off, off + len);
        console.log('[SPP-WRITE] cls=' + cls + ' len=' + b.length);
        console.log('[HEX] ' + toHex(b));
        console.log('[TXT] ' + toAscii(b));
      }
      return this.write(buf, off, len);
    };
    OS.write.overload('[B').implementation = function (buf) {
      const cls = owner(this);
      if (cls.toLowerCase().indexOf('bluetooth') >= 0) {
        const b = jbytes(buf);
        console.log('[SPP-WRITE] cls=' + cls + ' len=' + b.length);
        console.log('[HEX] ' + toHex(b));
        console.log('[TXT] ' + toAscii(b));
      }
      return this.write(buf);
    };
  });

  safe(function () {
    const S = Java.use('android.bluetooth.BluetoothSocket');
    S.connect.implementation = function () {
      console.log('[SPP-CONNECT] uuid=' + this.getRemoteDevice().getAddress());
      return this.connect();
    };
    S.getOutputStream.implementation = function () {
      console.log('[SPP-OUTPUT] opened');
      return this.getOutputStream();
    };
    S.getInputStream.implementation = function () {
      console.log('[SPP-INPUT] opened');
      return this.getInputStream();
    };
  });

  safe(function () {
    const A = Java.use('android.bluetooth.BluetoothAdapter');
    A.startDiscovery.implementation = function () {
      console.log('[BT-DISCOVERY] start');
      return this.startDiscovery();
    };
  });

  safe(function () {
    const L = Java.use('android.bluetooth.le.BluetoothLeScanner');
    L.startScan.overload('android.bluetooth.le.ScanCallback').implementation = function (cb) {
      console.log('[LE-SCAN] start');
      return this.startScan(cb);
    };
    L.startScan.overload('java.util.List', 'android.bluetooth.le.ScanSettings', 'android.bluetooth.le.ScanCallback').implementation = function (f, s, cb) {
      console.log('[LE-SCAN] start filtered=' + f);
      return this.startScan(f, s, cb);
    };
  });

  console.log('[READY] hooks installed');
});
