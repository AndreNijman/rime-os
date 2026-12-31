"""gt-menu.py old|new: a USB stick (Secure Boot, UEFI) whose kernel loads and whose initrd cannot be read. Nobody presses a key.
new: the message, 60 s later the menu, 10 s later its default entry again, so the message twice, and no kernel. old: what it did before."""
import importlib.util, json, os, re, struct, subprocess, sys, time, types
K=os.environ["LABROOT"]; W=K+"/lab/grub"; case,_,esc=sys.argv[1].partition("-"); n="menu-"+sys.argv[1]; iso=f"{W}/{n}.iso"; cfg=f"{K}/tmp/{case}/grub.cfg"
os.environ["RIME_OVMF"]=K+"/lab/fw"
def sh(*c): subprocess.run(c,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
if os.path.exists(iso): os.unlink(iso)
sh("xorriso","-indev",W+"/chk-good.iso","-outdev",iso,"-boot_image","any","replay","-overwrite","on","-rm","/images/pxeboot/initrd.img","--",
   "-map",cfg,"/boot/grub2/grub.cfg","-map",cfg,"/EFI/BOOT/grub.cfg","-map",cfg,"/EFI/fedora/grub.cfg","-commit")
f=open(iso,"rb"); f.seek(512); h=f.read(92); lba,=struct.unpack("<Q",h[72:80]); c,sz=struct.unpack("<II",h[80:88]); f.seek(lba*512); off=None
for i in range(c):
    e=f.read(sz)
    if e[:16].hex()=="28732ac11ff8d211ba4b00a0c93ec93b": off=struct.unpack("<Q",e[32:40])[0]*512
f.close()
for d in ("BOOT","fedora"): sh("mcopy","-o","-i",f"{iso}@@{off}",cfg,f"::/EFI/{d}/grub.cfg")
assert "initrd.img" not in subprocess.run(["xorriso","-indev",iso,"-find","/images/pxeboot"],capture_output=True,text=True).stdout
s=importlib.util.spec_from_file_location("iq",K+"/wt/installer/iso-qualify.py"); iq=importlib.util.module_from_spec(s); s.loader.exec_module(iq)
a=types.SimpleNamespace(work=W,mem=4096,smp=2,accel="kvm",no_network=True); rc=1
proc,ser,qmp=iq.start(a,n,iq.qemu_cmd(a,n,iso=iso,media="usb",firmware="uefi-sb"))
MSG=r"could not be read correctly"; KERNEL=r"Linux version \S+|EFI stub|Kernel panic"
try:
    first=ser.wait(MSG,300,proc=proc); at=ser.mark(); t=time.time(); time.sleep(3); qmp.screendump(f"{W}/{n}-message.png")
    back=ser.wait("safe graphics|"+KERNEL,240,since=at,proc=proc); print("60 s later:",back and back.group(0),round(time.time()-t,1),"s"); time.sleep(3); qmp.screendump(f"{W}/{n}-menu.png")   # the menu waits 10 s
    if esc:   # leave the menu that came back: what is behind it?
        at=ser.mark(); qmp.key("esc"); left=ser.wait("safe graphics|"+KERNEL,120,since=at,proc=proc); time.sleep(3); qmp.screendump(f"{W}/{n}-left.png")
        print(json.dumps({"case":n,"after_esc":left.group(0) if left else "nothing"})); print(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]","",ser.text()[at:])[-1500:]); rc=0 if left and left.group(0)=="safe graphics" else 1; raise SystemExit(rc)
    then=ser.wait(MSG+"|"+KERNEL,240,since=at,proc=proc); dt=round(time.time()-t,1); time.sleep(5); qmp.screendump(f"{W}/{n}-then.png")
    text=re.sub(r"\x1b\[[0-9;?]*[A-Za-z]","",ser.text()); after=then.group(0) if then else "nothing"
    r={"case":n,"message":bool(first),"then":after,"after_s":dt,"menu_drawn_again":len(re.findall(r"safe graphics",text))>1,"kernel_started":bool(re.search(KERNEL,text))}
    ok=bool(first) and ((after.startswith("could") and dt>=60 and not r["kernel_started"] and r["menu_drawn_again"]) if case=="new" else r["kernel_started"])
    print(json.dumps(r)); print(text[-1500:]); rc=0 if ok else 1
finally: iq.stop(proc,qmp); os.unlink(iso)
sys.exit(rc)
