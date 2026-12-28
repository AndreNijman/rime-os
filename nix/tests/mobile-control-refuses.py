"""rime_phone.py's fastboot half, with a stand-in fastboot that writes down what it is asked."""
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile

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
print("the check's judgements: right")
