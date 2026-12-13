import sys,struct
d=open(sys.argv[1],'rb').read()
assert d[:8]==b'btsnoop\x00', d[:8]
p=16; recs=[]
while p+24<=len(d):
    ol,il,flags,drops,ts=struct.unpack_from(">IIIIq",d,p); p+=24
    pkt=d[p:p+il]; p+=il
    recs.append((flags,ts,pkt))
def acl(pkt):
    if len(pkt)<9 or pkt[0]!=2: return None
    h,=struct.unpack_from("<H",pkt,1); l2len,cid=struct.unpack_from("<HH",pkt,5)
    return h&0xfff,cid,pkt[9:9+l2len]
mib=0; att=0
for flags,ts,pkt in recs:
    a=acl(pkt)
    if not a: continue
    h,cid,pl=a
    if cid!=4 or not pl: continue
    op=pl[0]
    if op in (0x12,0x52,0x1b,0x1d,0x1e) and len(pl)>=3:
        ah,=struct.unpack_from("<H",pl,1); val=pl[3:]
        if not val: continue
        att+=1
        tag="TX" if op in (0x12,0x52) else "RX"
        ismib = val[0] in (0x55,0x57)
        if ismib: mib+=1
        if ismib or att<=4:
            print(f"{tag} op{op:#04x} h{ah:#06x} {val.hex(' ')}")
print("ATT value ops:",att," Mibot(0x55/0x57) frames:",mib, file=sys.stderr)
