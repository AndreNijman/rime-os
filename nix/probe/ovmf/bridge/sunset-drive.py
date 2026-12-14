#!/usr/bin/env python3
"""sunset-drive.py SCENARIO: the bootc sunset matrix (sunset.sh run SCENARIO), one KVM guest at a time, on the disk
sunset.sh made (today's published bootc image + this tree's layer with the automatic move switched ON).

  move      Secure Boot on (Rime MOK only), network: `sudo rime update`, the real path, downloads the published
            payload and moves the machine; the next boot is NixOS (GRUB's default) and reaches the greeter; the user
            logs in at the greeter with the OLD password and their files are there; `rime update` runs on NixOS;
            the old system is still in the menu and boots, and refuses the bootc verbs by name.
  refused   the same machine with its disk too full for the move: `rime update` names the refusal, moves nothing,
            and the bootc update runs as before; the next boot is bootc.
  cut-early the power is cut (qemu killed) while `start` unpacks the closure, before its boot entry: the next bootc
            boot rolls the start back (rime-migrate-recover.service) and `rime update` is allowed again.
  cut-late  the power is cut right after the commit point (`== fsck gate after`): the next boot is NixOS.
  sb-off    `move`'s first half with Secure Boot off (the move only; payload downloaded again).

Runs inside localhost/rime-ovmf-probe (qemu, OVMF), driven by drive-bridge.py's VM class. Every record is a file
under /art (sunset.sh: evidence/vm/SCENARIO). The guest's console is the serial port: the published NixOS system does
not put a console there, so after the move (and only in this lab) console=ttyS0 is added to the moved system's
host.toml [boot] kernel_params and to the menu file rime-boot already wrote; nothing else of the moved system changes.
"""
import argparse
import importlib.machinery
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time

_l = importlib.machinery.SourceFileLoader("drive_bridge", os.path.join(os.path.dirname(__file__), "drive-bridge.py"))
_s = importlib.util.spec_from_loader("drive_bridge", _l)
D = importlib.util.module_from_spec(_s)
_l.exec_module(D)
VM, Timeout, record, say, SB_STATE, grub_menu, pick_ostree = (D.VM, D.Timeout, D.record, D.say, D.SB_STATE,
                                                               D.grub_menu, D.pick_ostree)
USER, PASS = D.USER, D.PASS
MOVED = "restart the computer to start Rime OS on NixOS"
STATE = "/var/lib/rime/nixos-bridge/state.json"
ATTEMPT = "/var/lib/rime/nixos-move/attempt.json"
FAIL_BOOT = r"Kernel panic|emergency mode|You are in emergency|Timed out waiting for device"


def fresh_work(a, tag):
    w = os.path.join(a.lab, f"sunset-{tag}")
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw", "-b",
                    os.path.join(a.lab, "disks", "A", "disk.raw"), f"{w}/disk.qcow2"], check=True)
    shutil.copy(a.vars, os.path.join(w, "vars.fd"))
    return w


def bootc_up(a, vm, prep=False):
    vm.login()
    vm.root()
    rc, out = record(vm, f"{vm.name}-boot", "cat /proc/cmdline; " + SB_STATE + "; mokutil --sb-state; rime --version;"
                     " systemctl is-active rime-migrate-recover.service; systemctl --failed --no-legend --no-pager",
                     ok=False)
    if "ostree=" not in out:
        raise Timeout(f"[{vm.name}] not the bootc (ostree) system")
    if a.sb and "SecureBoot efivar=1" not in out:
        raise Timeout(f"[{vm.name}] Secure Boot is not on")
    if prep:
        # guest-prep.sh A, inline (no payload disk): the "Fedora" entry shim's fallback makes on a real first boot
        record(vm, "guest-prep",
               "d=/dev/$(lsblk -no PKNAME \"$(blkid -L rime-root)\"); efibootmgr | grep -q ' Fedora' ||"
               " efibootmgr -q -c -d $d -p 2 -L Fedora -l '\\EFI\\fedora\\shimx64.efi'; efibootmgr -v")
    return out


def network(vm):
    return record(vm, f"{vm.name}-network", "for i in $(seq 60); do getent hosts ghcr.io && break; sleep 2; done;"
                  " ip -br addr; getent hosts ghcr.io", timeout=200)


def bootc_records(vm, name):
    return record(vm, name, f"cat {STATE} 2>/dev/null || echo NO-RECORD; echo; cat {ATTEMPT} 2>/dev/null ||"
                  " echo NO-ATTEMPT; echo; mount -o ro,subvolid=5 /dev/disk/by-label/rime-root /mnt 2>/dev/null ||"
                  " mount -o ro,subvolid=5 \"$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//')\" /mnt;"
                  " btrfs subvolume list /mnt | head -n 30; grep -nE '^### |source' /mnt/boot/grub2/custom.cfg;"
                  " ls -la /mnt/boot/grub2/ /mnt/boot/rime 2>&1 | head -n 30; cat /mnt/boot/grub2/rime-nixos.cfg 2>&1 |"
                  " head -n 40; umount /mnt; btrfs filesystem usage -b /var/home | head -n 12; ls -la /var/tmp", ok=False)


# The lab deployment's origin is an unresolvable name (the published image plus a test layer cannot carry the
# published signature), so the §27 trust gate holds a plain `rime update` before the move is even asked: measured on
# the first run, and asserted once per scenario by trust_gate_holds(). Every later bootc-side update passes
# --allow-unverified, which skips only that gate; the halt, the ramp and the move's own checks still run.
UPDATE = "rime update --allow-unverified"


def trust_gate_holds(vm):
    """A plain `rime update` on an image whose signature cannot be checked stops before the move: no attempt."""
    rc, out = record(vm, "trust-gate-holds", "rime update 2>&1 | tail -n 3; echo EXIT=${PIPESTATUS[0]};"
                     " ls /var/lib/rime/nixos-move/attempt.json /var/lib/rime/nixos-bridge/state.json 2>&1",
                     timeout=600, ok=False)
    if "EXIT=1" not in out or "No such file" not in out or out.count("No such file") != 2:
        raise Timeout("[bootc1] an unverifiable image did not stop rime update before the move")
    say(f"[{vm.name}] the trust gate holds the update and the move is never asked")


def run_update(vm, name, timeout=5400):
    """`rime update`, the real path, as root on the serial console."""
    t0 = time.time()
    rc, out = record(vm, name, UPDATE + " 2>&1 | tee /var/log/sunset-update.log; echo EXIT=${PIPESTATUS[0]}",
                     timeout=timeout, ok=False)
    say(f"[{vm.name}] rime update took {time.time() - t0:.0f}s")
    m = re.search(r"^EXIT=(\d+)", out, re.M)
    return (int(m.group(1)) if m else -1), out


def lab_console(vm):
    """Lab only: console=ttyS0 for the moved system (host.toml [boot] kernel_params, kept by every later generation,
    and the menu file rime-boot already wrote), so this driver can log in on the serial port."""
    record(vm, "lab-console", r"""set -e; mount -o subvolid=5 /dev/disk/by-label/rime-root /mnt
H=/mnt/@nixos/var/lib/rime/host.toml; cp $H /root/host.toml.before
python3 - $H <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
k = '"console=ttyS0,115200"'
m = re.search(r'^kernel_params = \[(.*)\]$', s, re.M)
if m:
    s = s[:m.start(1)] + (m.group(1) + ', ' if m.group(1).strip() else '') + k + s[m.end(1):]
else:
    assert s.count('\n[boot]\n') == 1 or s.startswith('[boot]\n'), s
    s = s.replace('[boot]\n', '[boot]\nkernel_params = [' + k + ']\n', 1)
open(p, 'w').write(s)
PY
diff /root/host.toml.before $H || true
M=/mnt/boot/grub2/rime-nixos.cfg; n=$(grep -cE '^\s*linux ' $M)
sed -i -E 's/^(\s*linux .*)$/\1 console=tty0 console=ttyS0,115200/' $M
test "$(grep -cE '^\s*linux .*console=ttyS0,115200' $M)" = "$n"; grep -nE '^\s*linux ' $M; sync; umount /mnt""",
           ok=True)


def nixos_up(a, vm, name):
    vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
    menu = grub_menu(vm, name)
    vm.expect(r"Welcome to (NixOS|Rime OS)|login: ", 900, fail=FAIL_BOOT)
    say(f"[{name}] NixOS is up on the serial console")
    return menu


def nixos_checks(a, vm, name):
    rc, out = record(vm, name, "for i in $(seq 120); do systemctl is-active -q greetd && break; sleep 1; done;"
                     " echo greetd=$(systemctl is-active greetd); id; cat /proc/cmdline; readlink /run/current-system;"
                     " cat /etc/os-release | head -n 6; " + SB_STATE + "; for m in / /nix /var/home /boot; do"
                     " findmnt -no TARGET,SOURCE,FSTYPE -M $m; done; systemctl --failed --no-legend --no-pager;"
                     " systemctl is-active rime-boot-good.service; echo last-user=$(cat /var/lib/rime-greet/last-user"
                     " 2>/dev/null); rime --version; echo NVIDIA=$(modinfo -F version nvidia 2>&1 | head -n1);"
                     " echo NVIDIA-SIGNER=$(modinfo -F signer nvidia 2>&1 | head -n1);"
                     " ls /var/lib/rime/switch 2>&1 | sed 's/^/SWITCH /'; cat /var/lib/rime/update.toml 2>&1 | head -n 5;"
                     " cd ~ && sha256sum -c .rime-lab/sums && cat Documents/note.txt",
                     timeout=300, ok=False)
    for want, why in (("greetd=active", "greetd is not active"), (": OK", "the user's files do not check")):
        if want not in out:
            raise Timeout(f"[{name}] {why}")
    if a.sb and "SecureBoot efivar=1" not in out:
        raise Timeout(f"[{name}] Secure Boot is not on under NixOS")
    return out


def greeter_login(a, vm, prefilled):
    time.sleep(5)
    vm.screendump(os.path.join(a.logs, "nixos-greeter.png"))
    if not prefilled:
        vm.type_keys(USER)
        vm.key("ret")
        time.sleep(2)
    vm.type_keys(PASS)
    vm.key("ret")
    say("[nixos] the OLD password typed at the greeter")
    time.sleep(60)
    vm.screendump(os.path.join(a.logs, "nixos-desktop.png"))
    rc, out = record(vm, "nixos-graphical-session",
                     "for i in $(seq 120); do loginctl list-sessions --no-legend | grep -q seat0 && break; sleep 1;"
                     " done; for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do echo --;"
                     " loginctl show-session $s -p Name -p Type -p Class -p Service -p State; done; echo --;"
                     " ps -u alex -o pid=,comm= | awk '$2 ~ /Hyprland|quickshell|niri/'", timeout=200, ok=False)
    blocks = [dict(ln.split("=", 1) for ln in b.split() if "=" in ln) for b in out.split("--")]
    if not any(b.get("Name") == USER and b.get("Service") == "greetd" and b.get("Type") == "wayland"
               and b.get("State") == "active" for b in blocks):
        raise Timeout("[nixos] no active greetd wayland session for the user after the greeter login")
    say("[nixos] the user is logged in through the greeter (greetd, wayland, active)")


def scenario_move(a):
    w = fresh_work(a, a.scenario)
    vm = VM(a, "bootc1", w)
    bootc_up(a, vm, prep=True)
    network(vm)
    record(vm, "gate", "cat /usr/share/rime-os/nixos-move.json; /usr/libexec/rime-nixos-move status; echo rc=$?;"
           " rime update --check 2>&1 | tail -n 5", timeout=300, ok=False)
    bootc_records(vm, "before")
    trust_gate_holds(vm)
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out:
        raise Timeout(f"[bootc1] rime update did not install the move (exit {rc})")
    rc2, rec = bootc_records(vm, "after-move")
    if '"done"' not in rec or '"installed"' not in rec:
        raise Timeout("[bootc1] the start record is not done or the attempt not installed")
    if "rime-nixos-move" in rec.split("ls -la /var/tmp")[-1]:
        raise Timeout("[bootc1] the download was not removed")
    record(vm, "guard", "rime update; echo rc=$?; rime rollback; echo rc=$?", ok=False)
    lab_console(vm)
    D.poweroff(vm)
    if a.scenario == "sb-off":
        return
    vm = VM(a, "nixos1", w)
    menu = nixos_up(a, vm, "nixos1")
    if "Rime" not in menu:
        raise Timeout("[nixos1] the menu has no Rime entry")
    vm.login()
    out = nixos_checks(a, vm, "nixos1-checks")
    vm.send("exit\n")
    greeter_login(a, vm, "last-user=alex" in out)
    vm.login()
    vm.root()
    record(vm, "nixos-rime-update-check", "rime update --check 2>&1 | tail -n 30; echo EXIT=$?", timeout=900, ok=False)
    rc, out = record(vm, "nixos-rime-update", "rime update 2>&1 | tail -n 60; echo EXIT=${PIPESTATUS[0]}",
                     timeout=5400, ok=False)
    record(vm, "nixos-generations", "rime generations 2>&1 | tail -n 20; ls -la /nix/var/nix/profiles/ | tail -n 8;"
           " grep -nE 'menuentry' /boot/grub2/rime-nixos.cfg | head", ok=False)
    D.poweroff(vm)
    # the way back: the ostree entry is still in the menu and boots the old system, which refuses the bootc verbs
    vm = VM(a, "back", w)
    pick_ostree(vm)
    bootc_up(a, vm)
    rc, out = record(vm, "back-guard", "rime update; echo rc=$?; cd /var/home/alex && sha256sum -c .rime-lab/sums",
                     ok=False)
    if "REFUSED [nixos-migration-started]" not in out:
        raise Timeout("[back] the old system does not refuse rime update after the move")
    D.poweroff(vm)


def scenario_refused(a):
    w = fresh_work(a, "refused")
    vm = VM(a, "bootc1", w)
    bootc_up(a, vm, prep=True)
    network(vm)
    # Too full for the move: the move needs its floor plus the download; leave less than that free.
    # / is the composefs image (33 MB, always full): measure the btrfs root the move writes to, through /var/home.
    record(vm, "fill", "avail=$(df -B1 --output=avail /var/home | tail -1); f=$(( avail - 12000000000 ));"
           " test $f -gt 0 && fallocate -l $f /var/home/alex/big.bin && chown alex: /var/home/alex/big.bin; sync;"
           " df -h /var/home; test -s /var/home/alex/big.bin", timeout=300)
    rc, out = run_update(vm, "rime-update-refused", timeout=1800)
    if MOVED in out or "REFUSED [" not in out or "keeps the current system up to date" not in out:
        raise Timeout("[refused] rime update did not name a refusal and carry on")
    rc2, rec = bootc_records(vm, "after-refusal")
    if "NO-RECORD" not in rec or '"refused"' not in rec:
        raise Timeout("[refused] a start record exists, or the attempt is not recorded as refused")
    D.poweroff(vm)
    vm = VM(a, "bootc2", w)
    bootc_up(a, vm)
    D.poweroff(vm)


def scenario_cut(a, early):
    w = fresh_work(a, a.scenario)
    vm = VM(a, "bootc1", w)
    bootc_up(a, vm, prep=True)
    network(vm)
    at = r"== install closure" if early else r"== fsck gate after"
    vm.send(UPDATE + " 2>&1 | tee /var/log/sunset-update.log\n")
    vm.expect(at, 5400, fail=r"REFUSED \[|did not run")
    if early:
        time.sleep(20)   # inside the closure unpack
    say(f"[{vm.name}] {at!r} seen: cutting the power (SIGKILL qemu)")
    vm.p.kill()
    vm.p.wait()
    vm.s.close(); vm.q.close(); vm.log.close()
    if early:
        vm = VM(a, "after-cut", w)
        bootc_up(a, vm)
        rc, out = record(vm, "recover", "systemctl status --no-pager rime-migrate-recover.service | head -n 5;"
                         " journalctl -b -u rime-migrate-recover.service --no-pager -o cat | tail -n 20;"
                         " /usr/libexec/rime-nixos-move status; rime update --check 2>&1 | tail -n 5", ok=False)
        rc2, rec = bootc_records(vm, "after-recover")
        if '"rolled back"' not in rec or "rime migrate recover" not in rec:
            raise Timeout("[cut-early] the start was not rolled back by recover at boot")
        if re.search(r"path @(nixos|nix|home|pre-nixos)$", rec, re.M):
            raise Timeout("[cut-early] a subvolume the start made is still there")
        if "nixos-migration-started" in out:
            raise Timeout("[cut-early] rime update is still refused after the recovery")
        D.poweroff(vm)
    else:
        vm = VM(a, "after-cut", w)
        vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
        menu = grub_menu(vm, "after-cut")
        booting = re.search(r"Booting `([^']*)'", vm.buf.decode("utf-8", "replace"))
        say(f"[after-cut] GRUB boots {booting.group(1) if booting else '?'}")
        if not booting or "Rime" not in booting.group(1) or "ostree" in booting.group(1):
            raise Timeout("[cut-late] past the commit point GRUB does not boot the NixOS entry")
        time.sleep(150)
        vm.screendump(os.path.join(a.logs, "cut-late-nixos.png"))
        vm.qmp("system_powerdown")
        vm.wait_off(300)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["move", "refused", "cut-early", "cut-late", "sb-off"])
    ap.add_argument("--lab", default="/lab")
    ap.add_argument("--logs", default="/art")
    ap.add_argument("--code", default="/ovmf/code-secboot.raw")
    a = ap.parse_args()
    a.kind, a.payload, a.no_backup, a.nic = "A", None, True, "user,model=virtio-net-pci"
    a.sb = a.scenario != "sb-off"
    a.vars = os.path.join(a.lab, "fw", "vars-sb-sunset.fd") if a.sb else "/ovmf/vars-sb-off.fd"
    a.work = None
    os.makedirs(a.logs, exist_ok=True)
    say(f"sunset {a.scenario}: Secure Boot {'ON (Rime MOK only)' if a.sb else 'OFF'}, network on")
    {"move": scenario_move, "sb-off": scenario_move, "refused": scenario_refused,
     "cut-early": lambda a: scenario_cut(a, True), "cut-late": lambda a: scenario_cut(a, False)}[a.scenario](a)
    say(f"SUNSET {a.scenario}: PASS")


if __name__ == "__main__":
    try:
        main()
    except Timeout as e:
        say(f"FAIL: {e}")
        sys.exit(1)
