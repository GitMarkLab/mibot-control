import sys, re
sys.path.insert(0, "/tmp/claude-1000/s/221702131635/scratchpad/pylib2")
from elftools.elf.elffile import ELFFile
from capstone import *
import subprocess
SO = "/tmp/claude-1000/s/221702131635/scratchpad/mitux/lib/armeabi-v7a/libcocos2dcpp.so"
elf = ELFFile(open(SO,"rb")); data = open(SO,"rb").read()
syms={}
for sec in elf.iter_sections():
    if sec.name in (".dynsym",".symtab"):
        for s in sec.iter_symbols():
            if s["st_value"] and s.name: syms[s.name]=(s["st_value"],s["st_size"])
addr2name={v[0]&~1:k for k,v in syms.items()}
def off(va):
    for seg in elf.iter_segments():
        if seg["p_type"]=="PT_LOAD" and seg["p_vaddr"]<=va<seg["p_vaddr"]+seg["p_filesz"]:
            return va-seg["p_vaddr"]+seg["p_offset"]
def dm(n):
    try: return subprocess.run(["c++filt",n],capture_output=True,text=True).stdout.strip()
    except Exception: return n
va=int(sys.argv[1],16); size=int(sys.argv[2]) if len(sys.argv)>2 else 80
thumb=va&1; va&=~1; o=off(va)
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB if thumb else CS_MODE_ARM)
for i in md.disasm(data[o:o+size],va):
    extra=""
    m=re.search(r"#(0x[0-9a-f]+)",i.op_str)
    if i.mnemonic.startswith(("bl","b")) and m:
        t=int(m.group(1),16)
        nm=addr2name.get(t)
        if nm: extra="   ; "+dm(nm)
    if "[pc" in i.op_str and i.mnemonic.startswith("ldr"):
        mm=re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]",i.op_str)
        if mm:
            lit=((i.address+4)&~3)+int(mm.group(1),0); lo=off(lit)
            if lo:
                val=int.from_bytes(data[lo:lo+4],"little"); extra=f"   ; lit={val:#x}"
                tgt=(lit+val)&0xffffffff
                if (tgt&~1) in addr2name: extra+=" -> "+dm(addr2name[tgt&~1])
    print(f"{i.address:8x}: {i.mnemonic:8s} {i.op_str}{extra}")
