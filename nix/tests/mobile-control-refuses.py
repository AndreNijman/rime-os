"""rime_phone.py's fastboot half, with a stand-in fastboot that writes down what it is asked."""
import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types

TOOL = sys.argv[1]
work = pathlib.Path(tempfile.mkdtemp())
(work / "bin").mkdir()
(work / "bin/fastboot").write_text(f"""#!{sys.executable}
import os, sys
open(os.environ["LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "devices":
    print(os.environ["PHONES"])
elif sys.argv[3] == "getvar":
    print("product: " + os.environ["PRODUCT"], file=sys.stderr)
""")
(work / "bin/fastboot").chmod(0o755)
# ssh is only looked for: a phone in fastboot is not logged in to.
(work / "bin/ssh").write_text("#!/bin/sh\nexit 255\n")
(work / "bin/ssh").chmod(0o755)
usb = work / "sys/bus/usb/devices/1-1"
usb.mkdir(parents=True)
(usb / "idVendor").write_text("18d1\n")
(usb / "idProduct").write_text("4ee0\n")

PARTS = ["boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo"]


def image_set(name, change=None):
    folder = work / name
    folder.mkdir()
    images = []
    for part in PARTS:
        (folder / f"{part}.img").write_text(part)
        images.append({"partition": f"{part}_b", "file": f"{part}.img", "sha256": hashlib.sha256(part.encode()).hexdigest()})
    manifest = {"format": "rime-mobile", "images": images}
    if change:
        change(folder, manifest)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder


def run(folder, phones="SERIAL\tfastboot", product="lynx"):
    log = work / "log"
    log.write_text("")
    done = subprocess.run(
        [sys.executable, TOOL, "flash-boot", str(folder), "--seconds", "1"], capture_output=True, text=True, check=False,
        env={"PATH": str(work / "bin"), "LOG": str(log), "PHONES": phones, "PRODUCT": product, "HOME": str(work),
             "RIME_PHONE_SYS": str(work / "sys")})
    return done, [line for line in log.read_text().splitlines() if "devices" not in line and "getvar" not in line]


def refused(what, folder, **more):
    done, wrote = run(folder, **more)
    assert done.returncode and not wrote, (what, done, wrote)
    assert "Traceback" not in done.stderr, (what, done.stderr)
    print(f"refused: {what}: {done.stderr.strip().splitlines()[-1]}")


good = image_set("good")
done, wrote = run(good)
want = [f"-s SERIAL flash {part}_b {good}/{part}.img" for part in PARTS] + ["-s SERIAL --set-active=b", "-s SERIAL reboot"]
assert wrote == want, (wrote, done)
print("a good set: slot B's five, the slot, a restart")

refused("another phone", good, product="stallion")
refused("two phones", good, phones="SERIAL\tfastboot\nOTHER\tfastboot")
refused("a damaged image", image_set("damaged", lambda f, m: (f / "boot.img").write_text("other")))
refused("slot A", image_set("slot-a", lambda f, m: m["images"][0].update(partition="boot_a")))
refused("devinfo", image_set("devinfo", lambda f, m: m["images"][0].update(partition="devinfo", file="devinfo.img")))
refused("a missing image", image_set("missing", lambda f, m: m["images"].pop()))

# What the check calls charging, with the currents a 7a showed on a 500 mA port.
sys.path.insert(0, str(pathlib.Path(TOOL).parent))
import rime_phone  # noqa: E402

for ma, result in ((120, "works"), (12, "even"), (-41, "even"), (-662, "BROKEN")):
    assert rime_phone.charge_result(ma)[0] == result, ma

# A console kept from a restart somebody asked for is no crash.
source = pathlib.Path(TOOL).with_name("agent.py").read_text(encoding="utf-8")
agent = {"__name__": "agent"}
exec(compile(source.rsplit("\nmain()", 1)[0], "agent", "exec"), agent)
kept = work / "pstore/1"
kept.mkdir(parents=True)
(kept / "console-ramoops-0").write_text("reboot: Restarting system\n")
assert agent["kept_crashes"](str(kept.parent)) == []
(kept / "console-ramoops-0").write_text("Kernel panic - not syncing: sysrq triggered crash\n")
(kept / "dmesg-ramoops-0").write_text("Oops#1 Part1\n")
assert len(agent["kept_crashes"](str(kept.parent))) == 2

bootconfig = work / "bootconfig"
for line, reason, reset in (('androidboot.bootreason = "reboot","uvlo","pmic","if"', "reboot,uvlo,pmic,if", True),
                            ('androidboot.bootreason = "reboot"', "reboot", False),
                            ("androidboot.bootreason = reboot", "reboot", False), ("", None, False)):
    bootconfig.write_text(f'androidboot.serialno = "SECRET"\n{line}\n')
    assert agent["boot_reason"](str(bootconfig)) == reason, line
    assert rime_phone.was_reset(reason) is reset, line
assert agent["boot_reason"](str(work / "none")) is None

# What the 7a kept of its first panic held the bootloader's log only.
kept_files = {name: base64.b64encode(text).decode() for name, text in {
    "sys/fs/pstore/console-ramoops-0": b"No kernel logs\n", "var/lib/systemd/pstore/1/console-ramoops-0": b"[0.0] Linux version 7.3\n",
    "sys/fs/pstore/dmesg-ramoops-0": b"Panic#1 Part1\n", "journal-of-the-start-before.txt": b"Linux version 7.3\n"}.items()}
assert rime_phone.kernel_logs(kept_files) == ["sys/fs/pstore/dmesg-ramoops-0", "var/lib/systemd/pstore/1/console-ramoops-0"]
print("the check's judgements: right")

# A phone that restarted: its network interface on this computer is new and has no address.
gadget = work / "cable/bus/usb/devices/3-1"
(gadget / "3-1:1.0/net/usb7").mkdir(parents=True)
(gadget / "idVendor").write_text("1d6b\n")
(gadget / "idProduct").write_text("0104\n")
rime_phone.SYS = str(work / "cable")
state = work / "address"
for name in ("ip", "nmcli", "sudo"):
    (work / "bin" / name).write_text(f"""#!{sys.executable}
import os, sys
words = [os.path.basename(sys.argv[0]), *sys.argv[1:]]
while words[0] == "sudo":
    words = words[2:] if words[1] == "-n" else sys.exit("a password")
words[0] = os.path.basename(words[0])
if words[1] == "-j":
    print(open({str(state)!r}).read())
    sys.exit()
open({str(work / 'log')!r}, "a").write(" ".join(words) + "\\n")
if words[1:3] == ["addr", "replace"]:
    open({str(state)!r}, "w").write('[{{"addr_info": [{{"local": "172.16.42.2"}}]}}]')
sys.exit(os.environ.get("REFUSE") == words[1] and "not allowed")
""")
    (work / "bin" / name).chmod(0o755)
os.environ["PATH"] = str(work / "bin")
log = work / "log"
want = ["nmcli device set usb7 managed no", "ip link set usb7 up", "ip addr replace 172.16.42.2/24 dev usb7"]
for start in range(2):  # twice, as after two restarts
    state.write_text('[{"addr_info": []}]')
    log.write_text("")
    assert rime_phone.ensure_address("172.16.42.1") is None
    assert log.read_text().splitlines() == want, log.read_text()
    assert rime_phone.ensure_address("172.16.42.1") is None
    assert log.read_text().splitlines() == want, "it did it again with the address there"
state.write_text('[{"addr_info": []}]')
os.environ["REFUSE"] = "link"
assert "no address on the cable" in rime_phone.ensure_address("172.16.42.1")
log.write_text("")
assert rime_phone.ensure_address("10.0.0.5") and rime_phone.ensure_address("phone.lan") is None
rime_phone.SYS = str(work / "sys")
log.write_text("")
assert rime_phone.ensure_address("172.16.42.1") is None and not log.read_text(), "it touched a network with no Rime phone"
print("the cable's address: put back after each restart, and nothing else touched")


# A phone that isn't paired refuses root. sshd shuts out a computer that keeps trying, so it is asked once.
class FakeLink:
    tried, paired = [], False

    def __init__(self, options, user):
        self.tried.append(user)
        if user == "root" and not self.paired:
            raise rime_phone.Failed("root@phone: Permission denied (publickey).")

    def close(self):
        pass


rime_phone.Link = FakeLink
options = types.SimpleNamespace(host="phone", port=22, identity=None, user="phone", as_user=False, state=work)
for _ in range(5):
    rime_phone.connect(options)
assert FakeLink.tried == ["root"] + ["phone"] * 5, FakeLink.tried
FakeLink.paired = True
rime_phone.connect(options, root=True)
FakeLink.tried.clear()
rime_phone.connect(options)
assert FakeLink.tried == ["root"], FakeLink.tried
print("a phone that refuses root is asked once")
