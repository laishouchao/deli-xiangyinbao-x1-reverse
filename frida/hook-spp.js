// Capture BluetoothSocket I/O (SPP) from com.feioou.print
console.log('[*] hook_spp loaded');

function b2h(b) {
  var s = '';
  for (var i = 0; i < b.length && i < 4000; i++) {
    var v = (b[i] & 0xff).toString(16);
    s += (v.length < 2 ? '0' + v : v) + ' ';
  }
  return s;
}

Java.perform(function () {
  var Sock = Java.use('android.bluetooth.BluetoothSocket');

  Sock.connect.implementation = function () {
    var r = this.connect.call(this);
    var dev = null;
    try { dev = this.getRemoteDevice().getAddress(); } catch (e) {}
    console.log('[SOCK] connect -> ' + dev + ' ret=' + r);
    return r;
  };

  Sock.getOutputStream.implementation = function () {
    var os = this.getOutputStream.call(this);
    console.log('[SOCK] getOutputStream -> ' + os.getClass().getName() + ' @' + os.hashCode());
    return os;
  };

  try {
    Sock.write.overload('[B', 'int', 'int').implementation = function (b, off, len) {
      var arr = Java.array('byte', b);
      var bytes = [];
      for (var i = off; i < off + len && i < arr.length; i++) bytes.push(arr[i] & 0xff);
      console.log('[W] len=' + len + ' :: ' + b2h(bytes));
      return this.write.call(this, b, off, len);
    };
    console.log('[*] hooked BluetoothSocket.write');
  } catch (e) { console.log('[!] write hook failed: ' + e); }

  try {
    Sock.read.overload('[B', 'int', 'int').implementation = function (b, off, len) {
      var n = this.read.call(this, b, off, len);
      if (n > 0) {
        var arr = Java.array('byte', b);
        var bytes = [];
        for (var i = off; i < off + n; i++) bytes.push(arr[i] & 0xff);
        console.log('[R] len=' + n + ' :: ' + b2h(bytes));
      }
      return n;
    };
    console.log('[*] hooked BluetoothSocket.read');
  } catch (e) { console.log('[!] read hook failed: ' + e); }

  var Dev = Java.use('android.bluetooth.BluetoothDevice');
  ['createRfcommSocketToServiceRecord', 'createInsecureRfcommSocketToServiceRecord'].forEach(function (m) {
    try {
      Dev[m].overload('java.util.UUID').implementation = function (u) {
        console.log('[DEV] ' + m + ' uuid=' + u + ' addr=' + this.getAddress());
        return this[m].call(this, u);
      };
    } catch (e) { console.log('[!] ' + m + ': ' + e); }
  });
  ['createRfcommSocket', 'createInsecureRfcommSocket'].forEach(function (m) {
    try {
      Dev[m].overload('int').implementation = function (ch) {
        console.log('[DEV] ' + m + ' channel=' + ch + ' addr=' + this.getAddress());
        return this[m].call(this, ch);
      };
    } catch (e) {}
  });

  // fallback: generic OutputStream.write on likely stream classes
  var names = ['android.bluetooth.BluetoothOutputStream', 'java.io.BufferedOutputStream',
               'java.io.DataOutputStream', 'java.io.PrintStream'];
  names.forEach(function (cn) {
    try {
      var C = Java.use(cn);
      C.write.overload('[B', 'int', 'int').implementation = function (b, off, len) {
        var arr = Java.array('byte', b);
        var bytes = [];
        for (var i = off; i < off + len && i < arr.length; i++) bytes.push(arr[i] & 0xff);
        console.log('[W:' + cn + '] len=' + len + ' :: ' + b2h(bytes));
        return this.write.call(this, b, off, len);
      };
      console.log('[*] hooked ' + cn + '.write');
    } catch (e) {}
  });
});
