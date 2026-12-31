"""gui-pages.py pages|enc: the window's pages that gui-drive.py does not reach, each read off the screen and kept as a picture.
pages: beside Windows (the partition page, its two refusals, the confirm page; nothing is installed and neither disk may change).
enc:   a whole-disk install with encryption left on, to the page with the recovery key."""
import importlib.util, json, os, re, subprocess, sys, time, types
K=os.environ["LABROOT"]; L=K+"/wt/nix/installer/lab"; mode=sys.argv[1]; os.environ["RIME_OVMF"]=K+"/lab/fw"
s=importlib.util.spec_from_file_location("gui",L+"/gui-drive.py"); gui=importlib.util.module_from_spec(s); s.loader.exec_module(gui); iq,drv=gui.iq,gui.drv
W=K+"/lab/run-"+mode; subprocess.run(["rm","-rf",W],check=True); os.makedirs(W); PW="labpass7"
def sh(c): return subprocess.run(["bash","-euc",c],check=True,stdout=subprocess.PIPE,text=True).stdout
if mode=="pages":
    sh('''source <(sed -n '/^windows_disk()/,/^}/p' %s/offline.sh); windows_disk %s/a.raw; cp --reflink=auto %s/a.raw %s/b.raw
       truncate -s 45G %s/b.raw; sgdisk -e -d 4 -d 5 %s/b.raw >/dev/null; sgdisk -n 4:0:0 -t 4:8304 %s/b.raw >/dev/null; sgdisk -G %s/b.raw >/dev/null'''%((L,)+(W,)*7))
    disks=["a.raw","b.raw"]
else: sh("truncate -s 24G %s/disk.raw"%W); disks=["disk.raw"]
blocks=lambda: [os.stat(W+"/"+d).st_mtime_ns for d in disks]
a=types.SimpleNamespace(work=W,iso=os.environ["ISO"],mem=4096,smp=4,accel="kvm",no_network=True)
cmd=iq.qemu_cmd(a,mode,iso=a.iso,media="usb",firmware="uefi-sb")+["-device","usb-tablet,bus=xhci.0"]
for i,d in enumerate(disks): cmd+=["-drive","if=none,id=t%d,format=raw,file=%s/%s"%(i,W,d),"-device","virtio-blk-pci,drive=t%d,serial=lab%d"%(i,i)]
before=blocks(); proc,ser,qmp=iq.start(a,mode,cmd); s=gui.Screen(qmp,W); facts={"pages":[]}
def page(name,pat,t=60):
    s.wait(pat,t); x=s.read(keep=name); s.read(); facts["pages"].append({"page":name,"text":x}); return x
def fill():
    s.click("Lowercase,?")
    for t in ("alex",PW,PW,"rime-lab-"+mode): s.key("ctrl","a"); drv.type_text(qmp,t); s.key("tab")
    s.read(keep="account-filled"); s.read(); s.click("Continue")
def mok():
    page("secureboot",r"Secure Boot")
    for f in ("One-time","Repeat"): s.at(*s.find(f)); drv.type_text(qmp,"labmok12")
    s.read(keep="secureboot-filled"); s.read(); s.click("Continue")
ok=False
try:
    page("welcome",r"no internet connection",360); s.click("Begin"); page("keyboard",r"Keyboard and time"); s.click("Continue")
    page("network",r"Network|Wi-Fi",120); s.click("Continue"); page("disk",r"Select a disk")
    if mode=="pages":
        s.at(500,298); s.read(); s.click("Continue"); page("mode-b",r"How should this disk"); s.click("Install into one partition")
        x=page("part-no-efi",r"Choose a partition"); facts["own_efi_asked"]="of its own here" in x
        s.click("Back"); s.wait(r"How should this disk",60); s.click("Back"); s.wait(r"Select a disk",60)
        s.at(500,228); s.read(); s.click("Continue"); page("mode-a",r"How should this disk"); s.click("Install into one partition")
        x=page("part",r"Choose a partition"); s.click("Continue"); time.sleep(2); page("part-after",r"Choose a partition|Create your account")
        if not re.search(r"Create your account",s.read()): s.click("unformatted"); s.read(); s.click("Continue")
        page("account",r"Create your account"); s.click("Continue"); time.sleep(2); page("account-empty",r"Username must")
        fill(); mok(); x=page("confirm",r"(?i)Type ERASE"); facts["inventory"]=[len(re.findall(w,x)) for w in ("KEPT","SHARED","ERASED")]
        ok=facts["own_efi_asked"] and facts["inventory"][0]>=3 and blocks()==before; facts["disks_untouched"]=blocks()==before
    else:
        s.click("Continue"); page("mode",r"How should this disk"); s.click("Use the entire"); page("account",r"Create your account"); fill()
        page("encrypt",r"Encrypt this disk"); s.click("Continue"); time.sleep(2); page("encrypt-empty",r"Choose a passphrase")
        s.click("Disk passphrase"); drv.type_text(qmp,"rimelab42x"); s.read(); s.click("Repeat passphrase"); drv.type_text(qmp,"rimelab42x"); s.read(keep="encrypt-filled"); s.read(); s.click("Continue")
        mok(); x=page("confirm",r"(?i)Type ERASE"); facts["says_encrypted"]="ENCRYPTED" in x and "NOT ENCRYPTED" not in x
        x,y=s.find("Type ERASE to confirm"); s.at(x+60,y+34)
        for c in "erase": s.key("shift",c)
        s.read(); s.click("Erase and install"); time.sleep(20); page("installing",r".")
        x=s.wait(r"WRITE THIS DOWN|(?i:installation failed|did not finish)",3600); s.read(keep="finished"); s.read()
        for _ in range(12): s.key("pgdn")
        s.read(keep="finished-below"); facts["last_page"]=x; ok=facts["says_encrypted"] and not re.search(r"(?i)installation failed",x)
        c=subprocess.run(["bash",K+"/syscheck.sh",W+"/disk.raw","plain"],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True); facts["installed_system"]=c.stdout; ok=ok and c.returncode==0
    rc=iq.report(a,mode,"pass" if ok else "fail",**facts)
except RuntimeError as e: s.read(keep="error"); rc=iq.report(a,mode,"fail",reason=str(e),**facts)
finally: iq.stop(proc,qmp)
for d in disks: os.unlink(W+"/"+d)
sys.exit(rc)
