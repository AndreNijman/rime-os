"""race.py MODE: the installed plain disk (a copy), with udev 25 s late on the firmware card's removal.
MODE old: the release's own rime-greet-wait-gpu; new: the fixed one, given to this start only (SMBIOS credentials)."""
import base64, importlib.util, os, re, sys, time, types
K=os.environ["LABROOT"]; mode=sys.argv[1]
s=importlib.util.spec_from_file_location("iq",K+"/wt/installer/iso-qualify.py"); iq=importlib.util.module_from_spec(s); s.loader.exec_module(iq)
import subprocess
os.environ["RIME_OVMF"]=K+"/lab/fw"; iq.OVMF=K+"/lab/fw"
W=K+"/lab/race"; os.makedirs(W,exist_ok=True); subprocess.run(["cp","--reflink=auto",K+("/lab/keep-old-plain.raw" if mode=="old2" else "/lab/run-plain/disk.raw"),W+"/disk.raw"],check=True); name="race-"+mode; B="/run/current-system/sw/bin"
rule='ACTION=="remove", SUBSYSTEM=="drm", KERNEL=="card0", PROGRAM="%s/sleep %s"\n'%(B,"7.4" if mode=="old2" else "25")
b=lambda t: base64.b64encode(t.encode()).decode()
udevd="[Service]\nExecStartPre=-/bin/sh -c 'PATH=%s; mkdir -p /run/udev/rules.d; echo %s | base64 -d > /run/udev/rules.d/01-slow.rules; echo %s | base64 -d > /run/new-wait'\n"%(B,b(rule),b(open(K+"/new-wait").read()))
greetd="[Service]\nTimeoutStartSec=120\n"
if mode=="new":
    greetd+="Environment=PATH=%s\nExecStartPre=\nExecStartPre=-%s/bash /run/new-wait\nExecStartPre=-/run/current-system/sw/libexec/rime-greetd\n"%(B,B)
cred=[]
for u,t in (("systemd-udevd.service",udevd),("greetd.service",greetd)):
    p="%s/%s.%s.cred"%(W,mode,u); open(p,"w").write("io.systemd.credential.binary:systemd.unit-dropin.%s=%s"%(u,b(t))); cred+=["-smbios","type=11,path="+p]
probe=r"""PATH=/run/current-system/sw/bin
sleep 150; exec > /dev/ttyS0 2>&1; echo; echo __Q_A__; uptime; cat /run/udev/rules.d/01-slow.rules; coredumpctl list --no-pager --no-legend; echo CORES
journalctl -b -o short-monotonic --no-pager | grep -E 'wait-gpu|dumped core|segfault|terminated|bochs-drm|sway: |sway\[|Started greetd|Starting greetd|Scheduled restart job|01-slow|udev-worker'
systemctl show greetd -p NRestarts -p ActiveState -p ExecStartPre; cat /run/udev/data/c226:0; pgrep -a sway | head -3
echo EARLIER; journalctl --list-boots --no-pager | tail -5; coredumpctl info --no-pager 2>&1 | cut -c1-200 | head -40; for b in -1 -2; do echo BOOT $b; journalctl -b $b -o short-precise --no-pager -p notice | cut -c1-200 | tail -45; done
echo JOBS; systemctl list-jobs --no-pager; ps -t ttyS0 -o pid,stat,etimes,wchan:24,args; loginctl --no-pager; echo __Q_B__
sleep 5; systemctl poweroff
"""
unit="[Unit]\nDefaultDependencies=no\nAfter=local-fs.target\n[Service]\nType=exec\nExecStart=/bin/sh -c 'echo %s | /run/current-system/sw/bin/base64 -d > /run/labprobe.sh; exec /bin/sh /run/labprobe.sh'\n"%b(probe)
for k,t in (("systemd.extra-unit.labprobe.service",unit),("systemd.unit-dropin.multi-user.target","[Unit]\nWants=labprobe.service\n")):
    p="%s/%s.%s.cred"%(W,mode,k); open(p,"w").write("io.systemd.credential.binary:%s=%s"%(k,b(t))); cred+=["-smbios","type=11,path="+p]
a=types.SimpleNamespace(work=W,mem=4096,smp=4,accel="kvm",no_network=True,timeout=600,user="alex",password="labpass7")
cmd=iq.qemu_cmd(a,name,disk=W+"/disk.raw",firmware="uefi-sb",display=True,vars_template=K+"/lab/fw/vars-mok.fd")+cred
proc,ser,qmp=iq.start(a,name,cmd)
try:
    t0=time.time(); rc=1; m=None
    for n in range(40):   # the screen every 15 s: a login screen that dies and comes back is visible
        m=ser.wait(r"__Q_B__",1.5,proc=proc); qmp.screendump("%s/%s-%03d.png"%(W,name,int(time.time()-t0)))
        if m or proc.poll() is not None: break
        time.sleep(max(0,15*(n+1)-(time.time()-t0)))
    t=ser.text(); i=t.rfind("__Q_A__"); print(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]","",t[i:])[-26000:]); rc=0 if m else 1
finally: iq.stop(proc,qmp)

sys.exit(rc)
