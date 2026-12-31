"""gt.py CASE: start lab/grub/grub-CASE.iso (Secure Boot, USB). good must reach the kernel; the others must show the message."""
import importlib.util, json, os, re, sys, time, types
K=os.environ["LABROOT"]; case={"initrd":"chk-good"}.get(sys.argv[1],sys.argv[1]); os.environ["RIME_OVMF"]=K+"/lab/fw"
if case in ("pages","winesp","enc"): import subprocess; sys.exit(subprocess.run([sys.executable,"-I",K+"/gui-pages.py",case]).returncode)
if case.startswith("menu-"): import subprocess; sys.exit(subprocess.run([sys.executable,"-I",K+"/gt-menu.py",case[5:]]).returncode)
s=importlib.util.spec_from_file_location("iq",K+"/wt/installer/iso-qualify.py"); iq=importlib.util.module_from_spec(s); s.loader.exec_module(iq)
GOOD=("chk-good",); W=K+"/lab/grub"; a=types.SimpleNamespace(work=W,mem=4096,smp=2,accel="kvm",no_network=True); n=case
proc,ser,qmp=iq.start(a,n,iq.qemu_cmd(a,n,iso=W+"/"+n+".iso",media="usb",firmware="uefi-sb"))
t=time.time(); rc=1
try:
    ser.wait(r"Loading the installer|Booting .Install",180,proc=proc); load=time.time()
    m=ser.wait(r"Linux version \S+|could not be read correctly",240,proc=proc); said=m.group(0) if m else "nothing"; dt=round(time.time()-t,1); load=round(time.time()-load,1)
    if case=="chk-kernel": ok=said.startswith("could")
    else:   # the initrd is only looked at by the kernel
        m2=ser.wait(r"could not be read correctly|Reached target .*[Ss]ysinit",240,proc=proc); then=m2.group(0) if m2 else "nothing"; ok=said.startswith("Linux") and then.startswith("could")==(case=="chk-initrd") and bool(m2); said+=" / "+then
    time.sleep(8); qmp.screendump(W+"/"+n+".png")
    if ok and case!="chk-good":
        at=ser.mark(); qmp.key("esc" if case=="chk-kernel" else "ret"); again=ser.wait(r"Install Rime OS|\*Install",120,since=at,proc=proc); qmp.screendump(W+"/"+n+"-after.png"); ok=bool(again); said+=" / menu again: %s"%bool(again)
    print(json.dumps({"case":case,"said":said,"seconds":dt,"load_s":load,"ok":ok})); print(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]","",ser.text())[-900:]); rc=0 if ok else 1
finally: iq.stop(proc,qmp)
sys.exit(rc)
