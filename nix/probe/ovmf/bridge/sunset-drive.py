#!/usr/bin/env python3
"""sunset-drive.py SCENARIO: the bootc sunset matrix (sunset.sh run SCENARIO), one KVM guest at a time, on the disk
sunset.sh made (today's published bootc image + this tree's layer with the automatic move switched ON).

  move      Secure Boot on (Rime MOK only), network: `sudo rime update`, the real path, downloads the published
            payload and moves the machine; the next boot is NixOS (GRUB's default) and reaches the greeter; the user
            logs in at the greeter with the OLD password and their files are there; `rime update` runs on NixOS;
            the old system is still in the menu and boots, and refuses the bootc verbs by name.
  after-move  `move` from its first NixOS boot on, on the disk the last `move` left (no second download).
  refused   the same machine with its disk too full for the move: `rime update` names the refusal, moves nothing,
            and goes on to the bootc update (which cannot succeed against the lab's unresolvable origin); the next
            boot is bootc.
  cut-early the power is cut (qemu killed) while `start` unpacks the closure, before its boot entry: the next bootc
            boot rolls the start back (rime-migrate-recover.service, which must end Result=success) and `rime update`
            is allowed again.
  cut-mid   the power is cut after the first activation, before switch-to-configuration writes the boot entry (the
            last moment before the commit point): recover deletes all four subvolumes the start made and ends
            Result=success; the next `rime update` retries the move once, it installs, and NixOS boots.
  cut-late  the power is cut right after the commit point (`== fsck gate after`): the next boot is NixOS; the old
            system from the menu has recover refuse by name (`committed`) and keep @nixos; then the whole NixOS half
            of `move` (greeter login, update, rollback, the way back).
  first-boot-fails  `move`, then (lab sabotage) every NixOS entry starts systemd.unit=emergency.target: the first NixOS
            start hangs in emergency mode and the power is cut, the second is cut in NixOS's initrd, and the third
            start must be the old system with no key pressed (GRUB's fallback, B1). The power is cut again while
            rime-migrate-recover takes the move back; at the next boot recover finishes it (Result=success), the record
            reads rolled back with `fallback: fellback`, the NixOS entry and subvolumes are gone, the automatic move
            does not retry and says why, and the boot after that is bootc again. `--mutant no-apply` removes the
            fallback's apply block after the sabotage: the scenario must then FAIL at the third start.
            With --kind=L (the passphrase) there is no sabotage: the moved system's own initrd cannot ask for the
            passphrase under Plymouth, so its two starts end in emergency mode by themselves; the third start is the
            old system, which takes the move back on that start (its serial port shows no status line to cut at).
  wrong-signer  B5: the published payload, but (lab only, a bind mount for this boot) the bridge's Rime MOK certificate
            is another key's, so the payload kernel is not signed by "the" MOK: `rime update` downloads, start refuses
            `payload-kernel-signature` after the closure, before /boot is written, rolls back, the update goes on to
            bootc, and the next boot is bootc with nothing of the start left.
  --kind=L  the scenario on the installer's LUKS layout (mkbootc.sh L: ESP, ext4 /boot, LUKS2 root): the TEST passphrase
            is typed at every bootc start on the keyboard and sent at every NixOS start on the serial console (both
            with Plymouth off in the lab). cut-late's first start after the cut is the moved system exactly as the
            move left it, and fails there (see plymouth-probe).
  --tpm     (with --kind=L) a software TPM (swtpm, its state kept for the whole scenario): on the first bootc boot
            rime-luks-enroll adds the recovery key and a TPM2 slot bound to PCR 7, /etc/crypttab and the kernel
            arguments get tpm2-device=auto as the installer writes them, and from the next start on NO start may ask
            for the passphrase: not bootc's, not NixOS's after the move, not the old system's from the menu.
  sb-off    `move`'s first half with Secure Boot off (the move only; payload downloaded again).
  sb-off-after  `after-move` on the disk the last `sb-off` left, Secure Boot still off.
  plymouth-probe  (--kind=L, a probe that asserts nothing after GRUB) `move`'s bootc half, then the moved system's
            first start exactly as the move left it: screen frames with no key, after Esc and after the passphrase.
            --probe-serial adds systemd's log on the serial port (Plymouth still on) to see why it fails.

Runs inside localhost/rime-ovmf-probe (qemu, OVMF; with --tpm localhost/rime-ovmf-tpm, the same plus swtpm), driven by drive-bridge.py's VM class. Every record is a file
under /art (sunset.sh: evidence/vm/SCENARIO). The guest's console is the serial port: the published NixOS system does
not put a console there, so after the move (and only in this lab) console=ttyS0 is added to the moved system's
host.toml [boot] kernel_params and to the menu file rime-boot already wrote; nothing else of the moved system changes.
"""
import argparse
import hashlib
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
VM, Timeout, say, SB_STATE, grub_menu, pick_ostree = (D.VM, D.Timeout, D.say, D.SB_STATE, D.grub_menu,
                                                       D.pick_ostree)
USER, PASS = D.USER, D.PASS


def record(vm, name, cmd, timeout=300, ok=True):
    """drive-bridge's record(), with a `set -e` step run in a subshell: the guest's root shell is the session every
    later step runs in, and `set -e` left set in it ends that shell at the next command that fails (an `ls` of a file
    that should not exist), which drops the driver back into the user's shell."""
    if cmd.startswith("set -e"):
        cmd = "(" + cmd + "\n)"
    return D.record(vm, name, cmd, timeout, ok)
MOVED = "restart the computer to start Rime OS on NixOS"
STATE = "/var/lib/rime/nixos-bridge/state.json"
ATTEMPT = "/var/lib/rime/nixos-move/attempt.json"
FAIL_BOOT = r"Kernel panic|emergency mode|You are in emergency|Timed out waiting for device"


def work_dir(a, tag):
    return os.path.join(a.lab, f"sunset-{tag}{a.suffix}")


def fresh_work(a, tag):
    w = work_dir(a, tag)
    shutil.rmtree(w, ignore_errors=True)
    os.makedirs(w)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw", "-b",
                    os.path.join(a.lab, "disks", a.kind, "disk.raw"), f"{w}/disk.qcow2"], check=True)
    shutil.copy(a.vars, os.path.join(w, "vars.fd"))
    if a.tpm:
        os.makedirs(os.path.join(w, "tpm"))
    return w


LUKS_UUID = "0d0d0d0d-7b4e-4a51-8d1c-d1d1d1d1d1d1"   # mkbootc.sh L
ASKED = re.compile(rb"Please enter passphrase|Enter passphrase for")


def swtpm(a, vm):
    """--tpm: one swtpm per start on the work directory's TPM state (it carries over, as one machine's TPM); it
    exits when QEMU lets go of it (--terminate)."""
    if not a.tpm:
        return []
    sock = os.path.join(vm.w, "swtpm.sock")
    if os.path.exists(sock):
        os.unlink(sock)
    vm.swtpm = subprocess.Popen(["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={vm.w}/tpm",
                                 "--ctrl", f"type=unixio,path={sock}", "--terminate",
                                 "--log", f"file={a.logs}/{a.kind}-{vm.name}.swtpm.log,level=2"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    for _ in range(100):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    return ["-chardev", f"socket,id=chrtpm,path={sock}", "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
            "-device", "tpm-crb,tpmdev=tpm0"]


def unlock(a, vm, nixos=False):
    """--kind=L: the passphrase at this start's LUKS prompt. Once the TPM slot is bound (--tpm) nothing is typed: a
    start that reaches a shell then opened the volume with the TPM, as nobody gave the passphrase.

    bootc: the lab disk's kernel arguments turn Plymouth off (mkbootc.sh L), so the prompt is on the serial console,
    and the passphrase is typed on the keyboard 3 s after it (vm.unlock).
    NixOS: lab_console turned Plymouth off too, so the prompt is on the serial console, and the passphrase is sent on
    the serial console, as nix/tests/bootmatrix.nix does. On the keyboard it was taken on the first NixOS start but not
    on the second (the menu hidden after the blessing): there the screen still showed the firmware's logo, Linux had
    drawn no console on it, and two tries 10 s and 70 s after the prompt both went unanswered
    (evidence/vm-L-plymouth/nixos2-keyboard/). (The start right after a late cut has no lab_console: screen_unlock.)"""
    if a.kind != "L" or a.tpm_bound:
        return
    if not nixos:
        vm.unlock()
        return
    vm.expect(r"Please enter passphrase", 900, fail=FAIL_BOOT)
    time.sleep(3)
    vm.send(D.LUKS_PASS + "\n")
    say(f"[{vm.name}] LUKS passphrase sent on the serial console")


def screen_unlock(a, vm):
    """--kind=L with the passphrase, the start right after a late cut: the NixOS entry boots exactly as the move left
    it (lab_console has not run), so nothing reaches the serial port and Plymouth (`splash`) asks on the screen. That
    is the moved machine's own configuration. Wait until the screen changes from GRUB's 'Booting' line, save it, give
    Plymouth 10 s more to ask, save the screen, type the passphrase and save the screen again. Whether the volume
    opened is shown afterwards: only a start that reaches the greeter is blessed (old-after-cut checks it)."""
    if a.kind != "L" or a.tpm_bound:
        return
    ppm = os.path.join(vm.w, "shot.ppm")

    def frame():
        r = vm.qmp("screendump", filename=ppm)
        if "error" in r:
            raise Timeout(f"[{vm.name}] screendump: {r}")
        with open(ppm, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    time.sleep(2)
    first, waited = frame(), 2
    while waited < 120 and frame() == first:
        time.sleep(2)
        waited += 2
    say(f"[{vm.name}] the screen changed {waited}s after GRUB handed over" if waited < 120 else
        f"[{vm.name}] the screen did not change in {waited}s")
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{vm.name}-screen-drawn.png"))
    time.sleep(10)
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{vm.name}-passphrase.png"))
    vm.type_keys(D.LUKS_PASS)
    vm.key("ret")
    say(f"[{vm.name}] LUKS passphrase typed on the keyboard at Plymouth (no serial console on this start)")
    time.sleep(30)
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{vm.name}-typed.png"))


def unlocked(a, vm):
    """--tpm after the binding: the start that just reached a shell asked for no passphrase."""
    if a.kind == "L" and a.tpm_bound:
        with vm.lock:
            asked = ASKED.search(vm.buf)
        if asked:
            raise Timeout(f"[{vm.name}] the TPM-bound volume asked for its passphrase: {asked.group(0)!r}")
        say(f"[{vm.name}] the LUKS root opened with no passphrase (TPM2, PCR 7)")


def tpm_bind(a, vm):
    """--tpm, on the first bootc start: what the installer does on a machine with a TPM (rime-luks-enroll, the
    crypttab option, the kernel argument), then a restart that must not ask."""
    record(vm, "tpm-enrol", f"set -e; dev=/dev/disk/by-uuid/{LUKS_UUID}; ls -la /dev/tpm*;"
           " PASSWORD=rimelabluks1 /usr/libexec/rime-luks-enroll --device $dev --recovery-out /root/recovery.txt;"
           " /usr/libexec/rime-luks-enroll --check --device $dev; cryptsetup luksDump $dev | grep -E 'tpm2|Keyslot|pcrs';"
           " cp /etc/crypttab /root/crypttab.before; sed -i -E 's/x-initrd.attach$/x-initrd.attach,tpm2-device=auto/'"
           " /etc/crypttab; grep -q 'tpm2-device=auto' /etc/crypttab; cat /etc/crypttab;"
           f" ostree admin kargs edit-in-place --append-if-missing=rd.luks.options={LUKS_UUID}=tpm2-device=auto;"
           " grep -h '^options' /boot/loader/entries/*.conf", timeout=600, ok=True)
    D.poweroff(vm)
    a.tpm_bound = True
    vm = VM(a, "bootc-tpm", vm.w)
    bootc_up(a, vm)
    return vm


def first_vm(a, w):
    """The first start on a fresh disk. NVRAM has no entry for it, so the firmware runs shim's fallback (fbx64), which
    writes the entry. With a TPM present, fallback resets the machine rather than starting the entry itself (so the
    TPM measures a clean start): QEMU runs with -no-reboot, so that reset ends this VM, and the real first start is
    the next one."""
    vm = VM(a, "bootc1", w)
    if not a.tpm:
        return vm
    vm.expect(r"Reset System", 300, fail=FAIL_BOOT)
    vm.p.wait(120)
    vm.s.close(); vm.q.close(); vm.log.close()
    say("[bootc1] shim's fallback wrote the boot entry and reset the machine (a TPM is present)")
    return VM(a, "bootc1b", w)


def bootc_up(a, vm, prep=False):
    unlock(a, vm)
    vm.login()
    unlocked(a, vm)
    vm.root()
    rc, out = record(vm, f"{vm.name}-boot", "cat /proc/cmdline; " + SB_STATE + "; mokutil --sb-state; rime --version;"
                     " systemctl is-active rime-migrate-recover.service; systemctl --failed --no-legend --no-pager",
                     ok=False)
    if "ostree=" not in out:
        raise Timeout(f"[{vm.name}] not the bootc (ostree) system")
    if a.sb and "SecureBoot efivar=1" not in out:
        raise Timeout(f"[{vm.name}] Secure Boot is not on")
    if prep:
        # guest-prep.sh, inline (no payload disk): the "Fedora" entry shim's fallback makes on a real first boot, on
        # the guest's ESP found by its partition type (A: partition 2; L: partition 1)
        record(vm, "guest-prep",
               "e=$(lsblk -lnpo NAME,PARTTYPE | awk 'tolower($2)==\"c12a7328-f81f-11d2-ba4b-00a0c93ec93b\"{print $1;"
               " exit}'); d=/dev/$(lsblk -no PKNAME $e); n=$(cat /sys/class/block/${e#/dev/}/partition);"
               " echo esp=$e disk=$d part=$n; efibootmgr | grep -q ' Fedora' ||"
               " efibootmgr -q -c -d $d -p $n -L Fedora -l '\\EFI\\fedora\\shimx64.efi'; efibootmgr -v")
    return out


def network(vm):
    return record(vm, f"{vm.name}-network", "for i in $(seq 60); do getent hosts ghcr.io && break; sleep 2; done;"
                  " ip -br addr; getent hosts ghcr.io", timeout=200)


def bootc_records(vm, name):
    return record(vm, name, f"cat {STATE} 2>/dev/null || echo NO-RECORD; echo; cat {ATTEMPT} 2>/dev/null ||"
                  " echo NO-ATTEMPT; echo; mount -o ro,subvolid=5 /dev/disk/by-label/rime-root /mnt 2>/dev/null ||"
                  " mount -o ro,subvolid=5 \"$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//')\" /mnt;"
                  " btrfs subvolume list /mnt | head -n 30; G=/mnt/boot; [ -e $G/grub2/custom.cfg ] || G=/boot;"
                  " grep -nE '^### |source' $G/grub2/custom.cfg;"
                  " ls -la $G/grub2/ $G/rime 2>&1 | head -n 30; cat $G/grub2/rime-nixos.cfg 2>&1 |"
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


UNTIL = "2027-01-14"   # sunset.sh's bootc_until in the lab gate


def notice_state(vm, name):
    """rime-update-check, as its timer runs it, and the state the update notice reads (T11, B4)."""
    rc, out = record(vm, name, "systemctl start rime-update-check.service; sleep 2; cat /run/rime-update/state",
                     timeout=300, ok=False)
    return dict(re.findall(r"^(move_\w+)=(.*)$", out, re.M))


def run_update(vm, name, timeout=5400):
    """`rime update`, the real path, as root on the serial console."""
    t0 = time.time()
    rc, out = record(vm, name, UPDATE + " 2>&1 | tee /var/log/sunset-update.log; echo EXIT=${PIPESTATUS[0]}",
                     timeout=timeout, ok=False)
    say(f"[{vm.name}] rime update took {time.time() - t0:.0f}s")
    m = re.search(r"^EXIT=(\d+)", out, re.M)
    return (int(m.group(1)) if m else -1), out


def lab_console(vm, probe=False):
    """Lab only: console=ttyS0 for the moved system (host.toml [boot] kernel_params, kept by every later generation,
    and the menu file rime-boot already wrote), so this driver can log in on the serial port.

    --kind=L with the passphrase: also plymouth.enable=0 rd.plymouth=0, which the lab's bootc disk has too (mkbootc.sh
    L), so the initrd asks on the serial console where the driver can answer. With Plymouth on, the moved system's
    initrd asks nobody: systemd-ask-password-plymouth.service cannot run (203/EXEC, systemd-tty-ask-password-agent is
    not in the initrd) and the console agent stands down while Plymouth runs (plymouth-probe --probe-serial,
    evidence/vm-L-plymouth/). Turning Plymouth off here is what lets the rest of the move be tested on LUKS."""
    words = ["console=ttyS0,115200"] + (["plymouth.enable=0", "rd.plymouth=0"] if vm.a.kind == "L" and not vm.a.tpm
                                         else [])
    suffix = " console=tty0 " + " ".join(words)
    if probe:
        # plymouth-probe --probe-serial: Plymouth stays on and tty0 stays /dev/console (last), as on the machine;
        # systemd logs into kmsg at info and the kernel prints that on the serial port too, despite `quiet`
        words = ["console=ttyS0,115200", "console=tty0", "loglevel=7", "printk.devkmsg=on",
                 "systemd.log_target=kmsg", "systemd.log_level=info"]
        suffix = " " + " ".join(words)
    params = ", ".join(f'"{x}"' for x in words)
    record(vm, "lab-console", r"""set -e; mount -o subvolid=5 /dev/disk/by-label/rime-root /mnt
H=/mnt/@nixos/var/lib/rime/host.toml; cp $H /root/host.toml.before
python3 - $H <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
k = '__PARAMS__'
m = re.search(r'^kernel_params = \[(.*)\]$', s, re.M)
if m:
    s = s[:m.start(1)] + (m.group(1) + ', ' if m.group(1).strip() else '') + k + s[m.end(1):]
else:
    assert s.count('\n[boot]\n') == 1 or s.startswith('[boot]\n'), s
    s = s.replace('[boot]\n', '[boot]\nkernel_params = [' + k + ']\n', 1)
open(p, 'w').write(s)
PY
diff /root/host.toml.before $H || true
# topology A keeps /boot in the btrfs root; the LUKS layout has it on its own ext4 partition, mounted at /boot
M=/mnt/boot/grub2/rime-nixos.cfg; [ -e $M ] || M=/boot/grub2/rime-nixos.cfg; n=$(grep -cE '^\s*linux ' $M)
sed -i -E 's/^(\s*linux .*)$/\1__SUFFIX__/' $M
test "$(grep -cE '^\s*linux .*console=ttyS0,115200' $M)" = "$n"; grep -nE '^\s*linux ' $M; sync; umount /mnt"""
           .replace("__PARAMS__", params).replace("__SUFFIX__", suffix), ok=True)


# The fallback's count (B1): EFI/rime/boot.env on the ESP the loader started from (LoaderDevicePartUUID), read-only.
ESP_ENV = ("u=$(tail -c +5 /sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f |"
           " tr -d '\\000' | tr A-Z a-z); d=$(readlink -f /dev/disk/by-partuuid/$u); echo loader-partuuid=$u dev=$d;"
           " findmnt -rno TARGET,OPTIONS -S \"$d\"; m=$(findmnt -rno TARGET -S \"$d\" | head -n1); r=;"
           " if [ -z \"$m\" ]; then mkdir -p /run/esp-ro; mount -o ro \"$d\" /run/esp-ro && m=/run/esp-ro r=1; fi;"
           " tr -d '#' < \"$m\"/EFI/rime/boot.env | sed 's/^/ENV /'; [ -z \"$r\" ] || umount /run/esp-ro")


def esp_env(vm, name):
    """{name: value} of the loader ESP's EFI/rime/boot.env, as this boot left it."""
    rc, out = record(vm, name, ESP_ENV, ok=False)
    return dict(re.findall(r"^ENV (\w+)=(\S*)", out, re.M))


def nixos_up(a, vm, name, hidden_ok=False):
    """Up to the serial login. The first NixOS boot draws GRUB's menu; once rime-boot-good has blessed a boot the
    menu is hidden and GRUB boots the default without drawing it (hidden_ok: an empty menu is then the answer)."""
    # hidden: with the passphrase disk the first serial output is the initrd's prompt, which unlock() then answers
    # (a lookahead, so the prompt is still ahead of the cursor)
    vm.expect(r"Booting `" + (r"|Reached target|(?=Please enter passphrase)" if hidden_ok else ""), 600,
              fail=FAIL_BOOT)
    menu = grub_menu(vm, name)
    if hidden_ok and not menu:
        say(f"[{name}] GRUB drew no menu (hidden after a blessed boot)")
    unlock(a, vm, nixos=True)
    vm.expect(r"Welcome to (NixOS|Rime OS)|login: ", 900, fail=FAIL_BOOT)
    say(f"[{name}] NixOS is up on the serial console")
    return menu


def nixos_checks(a, vm, name):
    unlocked(a, vm)
    rc, out = record(vm, name, "for i in $(seq 120); do systemctl is-active -q greetd && break; sleep 1; done;"
                     " echo greetd=$(systemctl is-active greetd); id; cat /proc/cmdline; readlink /run/current-system;"
                     " cat /etc/os-release | head -n 6; " + SB_STATE + "; for m in / /nix /var/home /boot; do"
                     " findmnt -no TARGET,SOURCE,FSTYPE -M $m; done; systemctl --failed --no-legend --no-pager;"
                     " systemctl is-active rime-boot-good.service; echo last-user=$(cat /var/lib/rime-greet/last-user"
                     " 2>/dev/null); rime --version; echo NVIDIA=$(modinfo -F version nvidia 2>&1 | head -n1);"
                     " echo NVIDIA-SIG=$(modinfo -F sig_id nvidia 2>&1 | head -n1)/$(modinfo -F sig_hashalgo nvidia 2>&1 | head -n1);"
                     " ls /var/lib/rime/switch 2>&1 | sed 's/^/SWITCH /'; cat /etc/rime/update.toml 2>&1 | head -n 5;"
                     " journalctl -b -o cat -u 'systemd-cryptsetup@*' 2>/dev/null | tail -n 8 | sed 's/^/CRYPT /';"
                     " cd ~ && sha256sum -c .rime-lab/sums && cat Documents/note.txt",
                     timeout=300, ok=False)
    for want, why in (("greetd=active", "greetd is not active"), (": OK", "the user's files do not check"),
                      ('channel = "edge"', "the moved system does not follow the edge channel")):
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
    vm.login()   # the serial console logged out after the checks: back in as the user to read the sessions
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
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    record(vm, "gate", "cat /usr/share/rime-os/nixos-move.json; /usr/libexec/rime-nixos-move status; echo rc=$?;"
           " rime update --check 2>&1 | tail -n 5", timeout=300, ok=False)
    bootc_records(vm, "before")
    # D1-D4: data in the old /var the move must carry (a VM image) and must name (an unknown service's state)
    record(vm, "seed-var", "set -e; mkdir -p /var/lib/libvirt/images /var/lib/sunset-lab-service;"
           " head -c 3000000 /dev/urandom > /var/lib/libvirt/images/lab.qcow2;"
           " echo kept > /var/lib/sunset-lab-service/state; cd / && sha256sum var/lib/libvirt/images/lab.qcow2 >"
           " /root/lab-var.sums; cat /root/lab-var.sums", ok=True)
    trust_gate_holds(vm)
    ns = notice_state(vm, "notice-before")
    if ns.get("move_state") != "moves" or ns.get("move_until") != UNTIL:
        raise Timeout(f"[bootc1] the update notice's state does not announce the move before it happens: {ns}")
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out:
        raise Timeout(f"[bootc1] rime update did not install the move (exit {rc})")
    if "/var/lib/sunset-lab-service" not in out:
        raise Timeout("[bootc1] the move's output does not name the /var state it leaves behind")
    rc3, vout = record(vm, "var-carried", "set -e; mount -o ro,subvol=@nixos /dev/disk/by-label/rime-root /mnt;"
                       " cd /mnt && sha256sum -c /root/lab-var.sums | sed 's|^|SUM |'; stat -c 'MODE %a %n'"
                       " /mnt/var/lib/rime/carry/var-report.txt; cat /mnt/var/lib/rime/carry/var-report.txt;"
                       " cd /; umount /mnt", ok=False)
    if "SUM var/lib/libvirt/images/lab.qcow2: OK" not in vout or \
            "MODE 644" not in vout or "/var/lib/sunset-lab-service" not in vout:
        raise Timeout("[bootc1] the VM image was not carried, or the /var report is missing or unreadable")
    rc2, rec = bootc_records(vm, "after-move")
    if '"done"' not in rec or '"installed"' not in rec:
        raise Timeout("[bootc1] the start record is not done or the attempt not installed")
    if "rime-nixos-move" in rec.split("ls -la /var/tmp")[-1]:
        raise Timeout("[bootc1] the download was not removed")
    record(vm, "guard", "rime update; echo rc=$?; rime rollback; echo rc=$?", ok=False)
    if a.scenario == "plymouth-probe":
        if a.probe_serial:
            lab_console(vm, probe=True)
        D.poweroff(vm)
        plymouth_probe(a, w)
        return
    lab_console(vm)
    D.poweroff(vm)
    if a.scenario == "sb-off":
        return
    after_move(a, w)


def plymouth_probe(a, w):
    """A probe, not a test: it asserts nothing after GRUB and always ends with the frames it saved. The moved LUKS
    system's first start exactly as the move left it (no lab_console: Plymouth on, no serial console). Frames every
    5 s for 45 s with no key pressed (does Plymouth's theme ever draw a passphrase field?), then Esc (Plymouth's text
    view, where the prompt is printed) and a frame, then the passphrase and frames up to 3 min (greeter or emergency).
    Read the frames: evidence/vm/plymouth-probe-L/."""
    vm = VM(a, "nixos-plymouth", w)
    vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
    grub_menu(vm, "nixos-plymouth")
    shot = lambda tag: vm.screendump(os.path.join(a.logs, f"{a.kind}-plymouth-{tag}.png"))
    for t in range(5, 50, 5):
        time.sleep(5)
        shot(f"t{t:03d}-nokey")
    vm.key("esc")
    time.sleep(3)
    shot("t048-esc")
    vm.type_keys(D.LUKS_PASS)
    vm.key("ret")
    say(f"[{vm.name}] Esc at 45 s, the passphrase typed at 48 s")
    prev = 48
    for t in (60, 90, 120, 180):
        time.sleep(t - prev)
        prev = t
        shot(f"t{t:03d}-typed")
    say(f"[{vm.name}] probe frames saved; the outcome is read from them, not asserted")
    cut(vm)


def scenario_after_move(a):
    """The NixOS half of `move` on the disk a previous `move` left in its work directory (no second download)."""
    src = "sb-off" if a.scenario == "sb-off-after" else "move"
    w = work_dir(a, src)
    if not os.path.exists(os.path.join(w, "disk.qcow2")):
        raise Timeout(f"[{a.scenario}] no moved disk: run the {src} scenario first")
    after_move(a, w, resumed=True)


def nixos_root(vm):
    """A root shell on the moved system. Rime on NixOS gives wheel passwordless sudo (nix/modules/security.nix,
    passwordlessSudo): there is no password prompt to answer, unlike on bootc."""
    vm.send("sudo -S -p 'SUDO''PW:' -i\n")
    m = vm.expect(r"SUDOPW:|root in |\]# ", 60)
    if m.group(0) == b"SUDOPW:":
        vm.send(PASS + "\n")
    time.sleep(2)
    vm.send("unset PROMPT_COMMAND; export PS1='ROOT# '; dmesg -n 1; stty cols 1000\n")
    vm.expect(r"ROOT# ", 60)


def pick_old(vm):
    """The old system from a menu rime-boot may have hidden (a blessed boot waits 1 s hidden; Esc, F4 or Shift shows
    it). Once the firmware has handed over to shim (BdsDxe's "starting" line; Esc before that is the firmware's own
    menu), F4 until GRUB draws the menu, then the first entry, which is the old system."""
    t0 = time.time()
    while time.time() - t0 < 120:
        with vm.lock:
            b = vm.buf
        if b"BdsDxe: starting" in b:
            break
        time.sleep(0.05)
    while time.time() - t0 < 180:
        with vm.lock:
            b = vm.buf
        # A key stops GRUB's countdown, so "The highlighted entry will be executed" may never be drawn: the help
        # line above the entries is the sign the menu is up.
        if b"highlighted entry" in b or b"Press enter to boot" in b:
            time.sleep(0.5)
            for _ in range(6):
                vm.key("up")
                time.sleep(0.2)
            vm.key("ret")
            say(f"[{vm.name}] menu shown with F4; the first entry picked")
            return
        if b"Linux version" in b or b"Booting `" in b:
            break
        vm.key("f4")
        time.sleep(0.1)
    raise Timeout(f"[{vm.name}] GRUB's menu could not be shown to pick the old system")


def after_move(a, w, resumed=False):
    vm = VM(a, "nixos1", w)
    menu = nixos_up(a, vm, "nixos1", hidden_ok=resumed)
    if "Rime" not in menu and not (resumed and not menu):
        raise Timeout("[nixos1] the menu has no Rime entry")
    vm.login()
    out = nixos_checks(a, vm, "nixos1-checks")
    vm.send("exit\n")
    greeter_login(a, vm, "last-user=alex" in out)
    nixos_root(vm)
    record(vm, "nixos-rime-update-check", "rime update --check 2>&1 | tail -n 30; echo EXIT=$?", timeout=900, ok=False)
    rc, out = record(vm, "nixos-rime-update", "rime update 2>&1 | tail -n 60; echo EXIT=${PIPESTATUS[0]}",
                     timeout=5400, ok=False)
    rc, gens = record(vm, "nixos-generations", "readlink /run/current-system; ls -la /nix/var/nix/profiles/ | tail -n 8;"
                      " grep -nE 'menuentry' /boot/grub2/rime-nixos.cfg | head", ok=False)
    links = dict(re.findall(r"(system-\d+)-link -> (/nix/store/\S+)", gens))
    if len(links) < 2:
        raise Timeout(f"[nixos1] rime update made no new generation: {sorted(links)}")
    newest = max(links, key=lambda k: int(k.split("-")[1]))
    older = max((k for k in links if k != newest), key=lambda k: int(k.split("-")[1]))
    D.poweroff(vm)
    # the new generation boots, then `rime rollback` makes the older one the default and it boots
    for name, want, then in (("nixos2", newest, "rime rollback 2>&1 | tail -n 8; echo EXIT=${PIPESTATUS[0]}"),
                             ("nixos3", older, None)):
        vm = VM(a, name, w)
        nixos_up(a, vm, name, hidden_ok=True)
        vm.login()
        unlocked(a, vm)
        nixos_root(vm)
        rc, out = record(vm, f"{name}-booted", "readlink /run/current-system; systemctl is-active greetd", ok=False)
        if links[want] not in out:
            raise Timeout(f"[{name}] booted {out.strip()[-120:]!r}, not {want} ({links[want]})")
        say(f"[{name}] booted {want}")
        env = esp_env(vm, f"{name}-boot-env")
        if env.get("rime_move") != "blessed":
            raise Timeout(f"[{name}] after a start that reached the greeter the fallback still counts: {env}")
        if then:
            rc, out = record(vm, f"{name}-rollback", then, timeout=600, ok=False)
            if "EXIT=0" not in out:
                raise Timeout(f"[{name}] rime rollback failed")
        D.poweroff(vm)
    # the way back: the ostree entry is still in the menu and boots the old system, which refuses the bootc verbs
    vm = VM(a, "back", w)
    pick_old(vm)
    bootc_up(a, vm)
    rc, out = record(vm, "back-guard", "rime update; echo rc=$?; cd /var/home/alex && sha256sum -c .rime-lab/sums",
                     ok=False)
    env = esp_env(vm, "back-boot-env")
    if env.get("rime_move") != "blessed":
        raise Timeout(f"[back] the fallback's count is not settled after NixOS was blessed: {env}")
    if "REFUSED [nixos-migration-started]" not in out:
        raise Timeout("[back] the old system does not refuse rime update after the move")
    D.poweroff(vm)


def scenario_refused(a):
    w = fresh_work(a, "refused")
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    # Too full for the move: the move needs its floor plus the download; leave less than that free.
    # / is the composefs image (33 MB, always full): measure the btrfs root the move writes to, through /var/home.
    record(vm, "fill", "avail=$(df -B1 --output=avail /var/home | tail -1); f=$(( avail - 12000000000 ));"
           " test $f -gt 0 && fallocate -l $f /var/home/alex/big.bin && chown alex: /var/home/alex/big.bin; sync;"
           " df -h /var/home; test -s /var/home/alex/big.bin", timeout=300)
    rc, out = run_update(vm, "rime-update-refused", timeout=1800)
    if MOVED in out or "REFUSED [" not in out or "keeps the current system up to date" not in out:
        raise Timeout("[refused] rime update did not name a refusal and carry on")
    if f"security updates until {UNTIL}" not in out:
        raise Timeout("[refused] the refusal does not name the last day of bootc security updates (B4)")
    ns = notice_state(vm, "notice-refused")
    if ns.get("move_state") != "refused" or ns.get("move_until") != UNTIL or not ns.get("move_fix"):
        raise Timeout(f"[refused] the update notice's state does not carry the refusal, the fix and the date: {ns}")
    rc2, rec = bootc_records(vm, "after-refusal")
    if "NO-RECORD" not in rec or '"refused"' not in rec:
        raise Timeout("[refused] a start record exists, or the attempt is not recorded as refused")
    D.poweroff(vm)
    vm = VM(a, "bootc2", w)
    bootc_up(a, vm)
    D.poweroff(vm)


def recover_unit(vm, name):
    """rime-migrate-recover.service once it has finished: ActiveState, Result and its journal. A unit still activating
    after two minutes is a failure in itself (recover deletes subvolumes in seconds)."""
    rc, out = record(vm, name, "for i in $(seq 120); do [ \"$(systemctl show -P ActiveState rime-migrate-recover.service)\""
                     " = activating ] || break; sleep 1; done; systemctl show -p ActiveState -p Result -p ExecMainStatus"
                     " rime-migrate-recover.service; journalctl -b -u rime-migrate-recover.service --no-pager -o cat |"
                     " tail -n 20; /usr/libexec/rime-nixos-move status; rime update --check 2>&1 | tail -n 5",
                     timeout=300, ok=False)
    # not anchored: the shell's OSC 3008 prompt sequence sits in front of the first line on the serial console
    props = dict(re.findall(r"(ActiveState|Result|ExecMainStatus)=(\w+)", out))
    say(f"[{vm.name}] rime-migrate-recover.service: {props}")
    return props, out


def cut_and_recover(a, vm, w, mode):
    """Cut the power at MODE's point inside `start`, then boot the old system: recover must roll the start back by
    itself, end with Result=success, and leave nothing the start made."""
    vm.p.kill()
    vm.p.wait()
    vm.s.close(); vm.q.close(); vm.log.close()
    vm = VM(a, "after-cut", w)
    bootc_up(a, vm)
    props, out = recover_unit(vm, "recover")
    # Result reads "success" while the start job still runs, so ActiveState must say it finished
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[cut-{mode}] rime-migrate-recover.service did not finish cleanly: {props}")
    rc2, rec = bootc_records(vm, "after-recover")
    if '"rolled back"' not in rec or "rime migrate recover" not in rec:
        raise Timeout(f"[cut-{mode}] the start was not rolled back by recover at boot")
    if re.search(r"path @(nixos|nix|home|pre-nixos)$", rec, re.M):
        raise Timeout(f"[cut-{mode}] a subvolume the start made is still there")
    if "nixos-migration-started" in out:
        raise Timeout(f"[cut-{mode}] rime update is still refused after the recovery")
    m = re.search(r'"recover_deleted": \[([^\]]*)\]', rec)
    deleted = sorted(re.findall(r'"(@[\w-]+)"', m.group(1))) if m else []
    say(f"[cut-{mode}] recover deleted {deleted}")
    if not re.search(r'"result": "starting"', rec):
        raise Timeout(f"[cut-{mode}] the attempt does not say the start was interrupted")
    return vm, deleted


def scenario_cut(a, mode):
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    at = {"early": r"== install closure", "mid": r"first activation rc=\d+", "late": r"== fsck gate after"}[mode]
    vm.send(UPDATE + " 2>&1 | tee /var/log/sunset-update.log\n")
    vm.expect(at, 5400, fail=r"REFUSED \[|did not run")
    if mode == "early":
        time.sleep(20)   # inside the closure unpack
    say(f"[{vm.name}] {at!r} seen: cutting the power (SIGKILL qemu)")
    if mode == "early":
        vm, deleted = cut_and_recover(a, vm, w, mode)
        D.poweroff(vm)
        return
    if mode == "mid":
        # Past the closure install, the /etc carry and the first activation; switch-to-configuration (which writes
        # the boot entry, the commit point) has not run. Everything the start made has long been committed to disk.
        vm, deleted = cut_and_recover(a, vm, w, mode)
        if deleted != ["@home", "@nix", "@nixos", "@pre-nixos"]:
            raise Timeout(f"[cut-mid] recover did not delete all four subvolumes the start made: {deleted}")
        # the retry: one interrupted start is tried once more, and this one finishes
        rc, out = run_update(vm, "rime-update-retry")
        if rc != 0 or MOVED not in out:
            raise Timeout(f"[cut-mid] the retried move did not install (exit {rc})")
        rc2, rec = bootc_records(vm, "after-retry")
        if '"done"' not in rec or '"installed"' not in rec:
            raise Timeout("[cut-mid] after the retry the start record is not done or the attempt not installed")
        lab_console(vm)
        D.poweroff(vm)
        vm = VM(a, "nixos1", w)
        nixos_up(a, vm, "nixos1")
        vm.login()
        nixos_checks(a, vm, "nixos1-checks")
        nixos_root(vm)   # the user's `systemctl poweroff` asks polkit on NixOS
        D.poweroff(vm)
        return
    vm.p.kill()
    vm.p.wait()
    vm.s.close(); vm.q.close(); vm.log.close()
    vm = VM(a, "after-cut", w)
    vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
    grub_menu(vm, "after-cut")
    screen_unlock(a, vm)
    booting = re.search(r"Booting `([^']*)'", vm.buf.decode("utf-8", "replace"))
    say(f"[after-cut] GRUB boots {booting.group(1) if booting else '?'}")
    if not booting or "Rime" not in booting.group(1) or "ostree" in booting.group(1):
        raise Timeout("[cut-late] past the commit point GRUB does not boot the NixOS entry")
    time.sleep(150)
    vm.screendump(os.path.join(a.logs, "cut-late-nixos.png"))
    if a.kind == "L" and not a.tpm_bound:
        # a start that stopped at the LUKS prompt or in emergency mode does not answer ACPI: cut it, and let the
        # blessed check below say whether it had reached the greeter
        cut(vm)
    else:
        vm.qmp("system_powerdown")
        vm.wait_off(300)
    # the old system, from the menu: recover refuses by name and removes nothing; the bootc verbs stay refused
    vm = VM(a, "old-after-cut", w)
    pick_old(vm)
    bootc_up(a, vm)
    env = esp_env(vm, "old-after-cut-boot-env")
    if env.get("rime_move") != "blessed":
        raise Timeout(f"[cut-late] the NixOS start after the cut did not reach the greeter (not blessed): {env}")
    props, out = recover_unit(vm, "recover-refuses")
    if "REFUSED [committed]" not in out:
        raise Timeout(f"[cut-late] recover did not refuse by name past the commit point: {props}")
    rc2, rec = bootc_records(vm, "after-cut-records")
    if not re.search(r"path @nixos$", rec, re.M):
        raise Timeout("[cut-late] recover removed the NixOS system past the commit point")
    lab_console(vm)
    D.poweroff(vm)
    # then the whole NixOS half, as after a finished move
    after_move(a, w, resumed=True)


def booting(vm, name):
    """The entry GRUB boots at this start, with no key pressed."""
    vm.expect(r"Booting `", 600, fail=r"Kernel panic")
    grub_menu(vm, name)
    m = re.search(r"Booting `([^']*)'", vm.buf.decode("utf-8", "replace"))
    title = m.group(1) if m else "?"
    say(f"[{name}] GRUB boots {title!r}")
    return title


def cut(vm):
    vm.p.kill()
    vm.p.wait()
    vm.s.close(); vm.q.close(); vm.log.close()


def sabotage(vm, strip_apply):
    """Lab only: every NixOS entry in the menu file starts emergency.target, so NixOS never reaches multi-user.target
    or rime-boot mark-good (a system that does not start). STRIP_APPLY (the VM mutant) also takes the fallback's apply
    block out of custom.cfg."""
    record(vm, "sabotage", r"""set -e; mount -o subvolid=5 /dev/disk/by-label/rime-root /mnt
M=/mnt/boot/grub2/rime-nixos.cfg; n=$(grep -cE '^\s*linux ' $M)
sed -i -E 's/^(\s*linux .*)$/\1 systemd.unit=emergency.target/' $M
test "$(grep -cE '^\s*linux .*systemd.unit=emergency.target' $M)" = "$n"
C=/mnt/boot/grub2/custom.cfg; grep -nE '^### ' $C
""" + (r"""python3 - $C <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
s2, k = re.subn(r"### BEGIN rime-migrate-fallback-apply ###\n.*?### END rime-migrate-fallback-apply ###\n", "", s, flags=re.S)
assert k == 1, k
open(p, "w").write(s2)
PY
grep -nE '^### ' $C
""" if strip_apply else "") + "sync; umount /mnt", ok=True)


def unanswered(a, vm):
    """first-boot-fails --kind=L: the moved system's start with no serial console. Nobody can type a passphrase that
    nothing asks for: wait past the initrd's 90 s device timeout, save the screen (emergency mode expected) and let the
    caller cut the power, as an owner holding the power button would."""
    time.sleep(150)
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{vm.name}-screen.png"))
    say(f"[{vm.name}] 150 s into a start that never asked for the passphrase (screen saved): cutting the power")


def scenario_first_boot_fails(a):
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out or "fallback armed" not in out:
        raise Timeout(f"[bootc1] rime update did not install the move with the fallback armed (exit {rc})")
    rc2, rec = bootc_records(vm, "after-move")
    if '"fallback": "armed"' not in rec or "rime-migrate-fallback ###" not in rec:
        raise Timeout("[bootc1] the record or custom.cfg does not show the fallback armed")
    env = esp_env(vm, "armed-boot-env")
    if env.get("rime_move") != "armed" or env.get("rime_boot_ok") != "0":
        raise Timeout(f"[bootc1] boot.env is not armed: {env}")
    # --kind=L with the passphrase: no sabotage. The moved system is left exactly as the move made it, and its own
    # start fails: its initrd's Plymouth password agent cannot run (systemd-ask-password-plymouth.service, 203/EXEC,
    # evidence/vm-L-plymouth/), so nothing asks for the passphrase and the root device times out into emergency mode.
    real = a.kind == "L" and not a.tpm
    if not real:
        lab_console(vm)
        sabotage(vm, a.mutant == "no-apply")
    D.poweroff(vm)
    # NixOS, first start: it hangs in emergency mode; the owner holds the power button
    vm = VM(a, "nixos-try1", w)
    title = booting(vm, "nixos-try1")
    if "Rime" not in title or "ostree" in title:
        raise Timeout(f"[nixos-try1] the first start after the move is not NixOS: {title!r}")
    if real:
        unanswered(a, vm)
    else:
        vm.expect(r"emergency mode|Emergency Mode|emergency\.target|Cannot open access to console", 900,
                  fail=r"login: |Reached target.*Multi-User")
        say("[nixos-try1] NixOS stopped in emergency mode: cutting the power")
    cut(vm)
    # second start: the power goes in the initrd (the kernel is quiet on the serial port: systemd's first status line
    # in the initrd is the first sign that NixOS started)
    vm = VM(a, "nixos-try2", w)
    title = booting(vm, "nixos-try2")
    if "Rime" not in title or "ostree" in title:
        raise Timeout(f"[nixos-try2] the second start is not NixOS: {title!r}")
    if real:
        unanswered(a, vm)
    else:
        vm.expect(r"OK  \] (Started|Reached|Finished|Listening)", 300)
        time.sleep(1)
        say("[nixos-try2] the power is cut while NixOS starts (in its initrd)")
    cut(vm)
    # third start: GRUB puts the old system back by itself; the power is cut again while recover takes the move back
    vm = VM(a, "fallback", w)
    title = booting(vm, "fallback")
    if "ostree" not in title:
        raise Timeout(f"[fallback] the third start is not the old system: {title!r}")
    if a.kind == "L":
        # the L bootc disk prints no systemd status lines on the serial port (it goes from the passphrase prompt to
        # the login prompt), so the cut in the middle of the take-back cannot be timed here: topology A covers it
        say("[fallback] L: no cut during the take-back; recover runs to the end on this start")
    else:
        # systemd shortens the status line to the console's width: the unit's name is what is always there
        vm.expect(r"Starting rime-migrate-recover", 600, fail=FAIL_BOOT)
        time.sleep(1)
        say("[fallback] rime-migrate-recover started: cutting the power")
        cut(vm)
        # fourth start: still the old system; recover finishes the take-back
        vm = VM(a, "after-fallback", w)
        title = booting(vm, "after-fallback")
        if "ostree" not in title:
            raise Timeout(f"[after-fallback] the old system did not stay the default: {title!r}")
    bootc_up(a, vm)
    props, out = recover_unit(vm, "recover")
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[after-fallback] rime-migrate-recover.service did not finish cleanly: {props}")
    if "did not start on this computer" not in out:
        raise Timeout("[after-fallback] rime-nixos-move status does not say NixOS did not start")
    if "nixos-migration-started" in out:
        raise Timeout("[after-fallback] rime update is still refused after the take-back")
    rc2, rec = bootc_records(vm, "after-take-back")
    if '"rolled back"' not in rec or '"fallback": "fellback"' not in rec:
        raise Timeout("[after-fallback] the record is not rolled back by the fallback")
    if re.search(r"path @(nixos|nix|home|pre-nixos)$", rec, re.M):
        kept = '"fallback_kept"' in rec
        say(f"[after-fallback] NixOS's subvolumes are still there (fallback_kept recorded: {kept})")
        if not kept:
            raise Timeout("[after-fallback] subvolumes left behind without fallback_kept")
    if re.search(r"### BEGIN rime-(boot|migrate-fallback)", rec) or "rime-nixos.cfg\n" in rec.split("ls -la")[1]:
        raise Timeout("[after-fallback] the NixOS boot entry or the fallback blocks are still in /boot")
    env = esp_env(vm, "fellback-boot-env")
    if env.get("rime_move") != "fellback":
        raise Timeout(f"[after-fallback] boot.env does not say fellback: {env}")
    rc, out = run_update(vm, "rime-update-after-fallback", timeout=1800)
    if MOVED in out or "did not start on this computer" not in out:
        raise Timeout("[after-fallback] rime update retried the move, or did not say why it does not")
    rc2, rec = bootc_records(vm, "after-update")
    if '"nixos-did-not-start"' not in rec:
        raise Timeout("[after-fallback] the attempt does not record that NixOS did not start")
    D.poweroff(vm)
    vm = VM(a, "bootc-again", w)
    title = booting(vm, "bootc-again")
    if "ostree" not in title:
        raise Timeout(f"[bootc-again] not the old system: {title!r}")
    bootc_up(a, vm)
    D.poweroff(vm)


def scenario_wrong_signer(a):
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    record(vm, "other-key", "set -e; cd /run; openssl req -x509 -newkey rsa:2048 -nodes -keyout lab-other.key -out"
           " lab-other.pem -subj /CN=sunset-lab-other -days 2 2>/dev/null; openssl x509 -in lab-other.pem -outform DER"
           " -out lab-other.der; mount --bind /run/lab-other.der /usr/share/rime-os/secureboot/rime-mok.der;"
           " sha256sum /usr/share/rime-os/secureboot/rime-mok.der /run/lab-other.der", ok=True)
    bootc_records(vm, "before")
    rc, out = run_update(vm, "rime-update-wrong-signer")
    if MOVED in out:
        raise Timeout("[bootc1] the move installed a kernel the (lab) Rime MOK did not sign")
    rc2, rec = bootc_records(vm, "after-refusal")
    rc3, steps = record(vm, "record-steps", "python3 -c 'import json; r = json.load(open(\"%s\")); print(\"STEPS\","
                        " r[\"steps\"][-2:]); print(\"FAILED\", r.get(\"failed\"))'" % STATE, ok=False)
    if "STEPS ['install closure', 'rolled back']" not in steps or "payload-kernel-signature" not in out + rec + steps:
        raise Timeout("[bootc1] the start did not roll back right after the closure, refusing the kernel")
    # (custom.cfg's rime-secureboot-key block is the old system's own, there before the start)
    if re.search(r"path @(nixos|nix|home|pre-nixos)$", rec, re.M) or re.search(r"### BEGIN rime-(boot|migrate-fallback)", rec):
        raise Timeout("[bootc1] the start left a subvolume or a GRUB block behind")
    if "keeps the current system up to date" not in out:
        raise Timeout("[bootc1] rime update did not go on to the bootc update")
    D.poweroff(vm)
    vm = VM(a, "bootc2", w)
    title = booting(vm, "bootc2")
    if "ostree" not in title:
        raise Timeout(f"[bootc2] not the bootc system: {title!r}")
    bootc_up(a, vm)
    D.poweroff(vm)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["move", "after-move", "refused", "cut-early", "cut-mid", "cut-late",
                                         "sb-off", "sb-off-after", "first-boot-fails", "wrong-signer",
                                         "plymouth-probe"])
    ap.add_argument("--mutant", choices=["no-apply"], default=None)
    ap.add_argument("--kind", choices=["A", "L"], default="A")
    ap.add_argument("--tpm", action="store_true")
    ap.add_argument("--probe-serial", action="store_true", help="plymouth-probe: systemd's log on the serial port")
    ap.add_argument("--lab", default="/lab")
    ap.add_argument("--logs", default="/art")
    ap.add_argument("--code", default="/ovmf/code-secboot.raw")
    a = ap.parse_args()
    if a.tpm and a.kind != "L":
        ap.error("--tpm needs --kind=L")
    if a.scenario == "plymouth-probe" and (a.kind != "L" or a.tpm):
        ap.error("plymouth-probe needs --kind=L without --tpm (the passphrase disk)")
    if a.kind == "L" and a.scenario == "first-boot-fails" and (a.tpm or a.mutant):
        ap.error("first-boot-fails on L runs with the passphrase and no mutant (the failure is the real one)")
    if a.kind == "L" and a.scenario not in ("move", "after-move", "refused", "cut-early", "cut-mid", "cut-late",
                                            "plymouth-probe", "first-boot-fails"):
        ap.error(f"{a.scenario} runs on topology A only")
    a.suffix = ("-L" if a.kind == "L" else "") + ("-tpm" if a.tpm else "")
    a.tpm_bound = a.tpm and a.scenario == "after-move"   # after-move resumes a disk whose slot is already bound
    a.vm_extra = lambda vm: swtpm(a, vm)
    a.payload, a.no_backup, a.nic = None, True, "user,model=virtio-net-pci"
    a.mem = 4096   # the build host runs other VMs and builds: 4 GB and 4 vCPUs per guest, one guest at a time
    a.sb = a.scenario not in ("sb-off", "sb-off-after")
    a.vars = os.path.join(a.lab, "fw", "vars-sb-sunset.fd") if a.sb else "/ovmf/vars-sb-off.fd"
    a.work = None
    os.makedirs(a.logs, exist_ok=True)
    say(f"sunset {a.scenario}: Secure Boot {'ON (Rime MOK only)' if a.sb else 'OFF'}, network on, disk {a.kind}"
        + (" (LUKS2" + (", TPM2-bound)" if a.tpm else ", passphrase)") if a.kind == "L" else ""))
    {"move": scenario_move, "plymouth-probe": scenario_move, "after-move": scenario_after_move, "sb-off": scenario_move,
     "sb-off-after": scenario_after_move, "refused": scenario_refused,
     "cut-early": lambda a: scenario_cut(a, "early"), "cut-mid": lambda a: scenario_cut(a, "mid"),
     "cut-late": lambda a: scenario_cut(a, "late"),
     "first-boot-fails": scenario_first_boot_fails, "wrong-signer": scenario_wrong_signer}[a.scenario](a)
    say(f"SUNSET {a.scenario}: PASS")


if __name__ == "__main__":
    try:
        main()
    except Timeout as e:
        say(f"FAIL: {e}")
        sys.exit(1)
