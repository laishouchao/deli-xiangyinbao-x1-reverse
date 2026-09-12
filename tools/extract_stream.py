"""从 btsnoop HCI 日志中提取 得力相印包X1 打印机的 RFCOMM(DLCI=2) 应用字节流。
关键点：RFCOMM UIH 帧 Control=0xFF (P/F=1) 时，长度字段后还有 1 个 credit 字节，
        头部为 5 字节而非 4 字节；帧尾 FCS 不计入数据。
"""
import struct, sys, zlib

def load(fn='hci5.cfa'):
    d = open(fn,'rb').read()
    off = 16; recs=[]
    while off + 24 <= len(d):
        orig, incl, flags, drops, ts = struct.unpack('>IIIIq', d[off:off+24]); off += 24
        pkt = d[off:off+incl]; off += incl
        recs.append((flags, pkt))
    return recs

def streams(fn='hci5.cfa'):
    recs = load(fn)
    bufs={}; segs=[]
    for ri,(flags,pkt) in enumerate(recs):
        if not pkt or pkt[0]!=0x02: continue
        dd = 1 if (flags & 1) else 0
        b = pkt[1:]
        if len(b)<4: continue
        hf, dlen = struct.unpack('<HH', b[:4]); h=hf&0xFFF; pb=(hf>>12)&3
        key=(h,dd)
        if pb in (0,2): bufs[key]=bytearray(b[4:4+dlen])
        else: bufs.setdefault(key,bytearray()).extend(b[4:4+dlen])
        data=bytes(bufs[key])
        if len(data)<4: continue
        l2len,cid=struct.unpack('<HH',data[:4])
        if len(data)<4+l2len: continue
        l2=data[4:4+l2len]; bufs[key]=bytearray()
        if cid in (1,2): continue
        o,n=0,len(l2)
        while o+4<=n:
            addr=l2[o]; ctrl=l2[o+1]
            if l2[o+2]&1: ln= l2[o+2]>>1; hdr=3
            else: ln=(l2[o+2]>>1)|(l2[o+3]<<7); hdr=4
            # UIH (ctrl & 0xef)==0xef 且 P/F=1 -> 附加 1 字节 credit
            if (ctrl & 0xef)==0xef and (ctrl & 0x10): hdr += 1
            st=o+hdr
            if st+ln > n-1: break
            if (addr>>2)!=0:
                segs.append((ri, dd, addr>>2, bytes(l2[st:st+ln])))
            o=st+ln+1   # +FCS
    out={}
    for ri,dd,dl,info in segs:
        out.setdefault((dd,dl), bytearray()).extend(info)
    return {k: bytes(v) for k,v in out.items()}

if __name__ == '__main__':
    st = streams(sys.argv[1] if len(sys.argv)>1 else 'hci5.cfa')
    for k,v in sorted(st.items()):
        print('dir=%d dlci=%d  %d bytes' % (k[0], k[1], len(v)))
    host = st.get((0,2), b'')
    open('host.bin','wb').write(host)
    dev  = st.get((1,2), b'')
    open('dev.bin','wb').write(dev)
    print('host.bin / dev.bin written')
