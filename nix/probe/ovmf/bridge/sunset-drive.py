#!/usr/bin/env python3
"""sunset-drive.py SCENARIO: the bootc sunset matrix (sunset.sh run SCENARIO), one KVM guest at a time, on the disk
sunset.sh made (today's published bootc image + this tree's layer with the automatic move switched ON).

  move      Secure Boot on (Rime MOK only), network: `sudo rime update`, the real path, downloads this tree's
            payload from the lab registry and moves the machine; the next boot is NixOS (GRUB's default) and reaches the greeter; the user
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
            `--mutant no-commit` has the recover unit run a copy without `--commit-after` (lab drop-in): with the cut
            the moment the unit finishes, the scenario must then FAIL on the subvolumes left behind.
            Between the two NixOS starts the old system is picked from the menu once: GRUB counts that start too,
            and recover must give it back (boot.env tried1 again), so it never counts against NixOS (B1).
            With --kind=L the passphrase is typed at Plymouth's prompt on every NixOS start, so each fails for the
            sabotage, not for an unanswered prompt; the second is cut 5 s after the passphrase; the third start is
            the old system, which takes the move back on that start (its serial port shows no status line to cut at).
  blessing-fails  `move`, then (lab sabotage) every NixOS entry starts with systemd.mask=rime-boot-good.service:
            NixOS starts well (the greeter, good-boots.json) but cannot record it for GRUB. After two such starts
            GRUB starts the old system; recover must see the good start, set the count to blessed and take nothing
            back, and the next start is NixOS again.
  machines  the per-machine gate in the guest (bind-mounted over the lab layer's gate, one form at a time): a
            malformed list and a list without this machine read as off (no bridge call, no registry request, no
            notice, no attempt); the list naming this machine (rime-nixos-move machine-id) moves it, and NixOS starts.
  wrong-signer  B5: the published payload, but (lab only, a bind mount for this boot) the bridge's Rime MOK certificate
            is another key's, so the payload kernel is not signed by "the" MOK: `rime update` downloads, start refuses
            `payload-kernel-signature` after the closure, before /boot is written, rolls back, the update goes on to
            bootc, and the next boot is bootc with nothing of the start left.
  --kind=L  the scenario on the installer's LUKS layout (mkbootc.sh L: ESP, ext4 /boot, LUKS2 root): the TEST passphrase
            is typed on the keyboard at every start. bootc: the lab disk's kernel arguments turn Plymouth off
            (mkbootc.sh), so its prompt is on the serial console. NixOS: Plymouth stays on, as the move left it, and
            the passphrase is typed once its prompt is on the screen (prompt_on_screen, as nix/tests/seamless-boot.nix
            reads it); lab_console makes tty0 the last console= (the kernel's /dev/console) and adds
            plymouth.ignore-serial-consoles, so Plymouth draws its splash as on a machine with no serial port.
  --tpm     (with --kind=L) a software TPM (swtpm, its state kept for the whole scenario): on the first bootc boot
            rime-luks-enroll adds the recovery key and a TPM2 slot bound to PCR 7, /etc/crypttab and the kernel
            arguments get tpm2-device=auto as the installer writes them, and from the next start on NO start may ask
            for the passphrase: not bootc's, not NixOS's after the move, not the old system's from the menu.
            With sb-off the slot is bound under Secure Boot (rime-luks-enroll binds none with it off), then Secure
            Boot is turned off in the firmware with its keys kept: PCR 7 changes, and every later start asks.
  sb-off    `move`'s first half with Secure Boot off (the move only; payload downloaded again).
  sb-off-after  `after-move` on the disk the last `sb-off` left, Secure Boot still off.
  console-probe  (--kind=L) `move`'s bootc half, then two NixOS starts that differ only in the order of console=:
            ttyS0 last (the order the lab used before), then tty0 last, both without plymouth.ignore-serial-consoles.
            Each saves the screen, looks for Plymouth's prompt on it, types the passphrase and records whether the
            serial login came up.

Runs inside localhost/rime-ovmf-probe (qemu, OVMF; with --tpm localhost/rime-ovmf-tpm, the same plus swtpm), driven by drive-bridge.py's VM class. Every record is a file
under /art (sunset.sh: evidence/vm/SCENARIO). The guest's console is the serial port: the NixOS system does not put a
console there, so after the move (and only in this lab) console=ttyS0 is added to the moved system's host.toml [boot]
kernel_params and to the menu file rime-boot already wrote; nothing else of the moved system changes. The payload comes
from lab-registry.py, started here when sunset.sh step payload made one ($LAB/registry); its request log is
/art/registry.log.
"""
import argparse
import atexit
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


def passphrase(a):
    """--kind=L and no TPM slot bound yet: this start asks for the passphrase."""
    return a.kind == "L" and not a.tpm_bound


def unlock(a, vm, nixos=False):
    """--kind=L: the passphrase at this start's LUKS prompt. Once the TPM slot is bound (--tpm) nothing is typed: a
    start that reaches a shell then opened the volume with the TPM, as nobody gave the passphrase.
    bootc: the prompt is on the serial console (mkbootc.sh L turns Plymouth off there) and vm.unlock types it.
    NixOS: Plymouth asks on the screen (screen_unlock)."""
    if not passphrase(a):
        return
    if nixos:
        screen_unlock(a, vm)
    else:
        vm.unlock()


def frame(vm):
    """(width, height, RGB bytes) of the guest's screen now (QMP screendump, PPM)."""
    ppm = os.path.join(vm.w, "frame.ppm")
    r = vm.qmp("screendump", filename=ppm)
    if "error" in r:
        raise Timeout(f"[{vm.name}] screendump: {r}")
    with open(ppm, "rb") as f:
        data = f.read()
    m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+(\d+)\s", data)
    if not m:
        raise Timeout(f"[{vm.name}] screendump is not a PPM")
    return int(m.group(1)), int(m.group(2)), data[m.end():]


def prompt_on_screen(vm):
    """Plymouth's passphrase prompt is on the screen, on the raw frame: the splash's mark in colour in the lockup's
    box, lit pixels in the band under it (54 % to 66 % of the height) where the prompt is, and nothing lit above or
    below the two, as GRUB's menu and a text console have. Any hue counts: the first start draws the mark in Rime
    Blue, and a start after a login in the owner's accent (rime-plymouth-accent), which follows the wallpaper."""
    w, h, px = frame(vm)

    def lit(y0, y1, x0, x1, step=1):
        n = 0
        for y in range(int(h * y0), int(h * y1), step):
            for i in range((y * w + x0) * 3, (y * w + x1) * 3, 3 * step):
                # PIL's convert("L"): L = R * 299/1000 + G * 587/1000 + B * 114/1000
                n += (px[i] * 299 + px[i + 1] * 587 + px[i + 2] * 114) // 1000 > 120
        return n
    mark = 0
    for y in range(int(h * 0.39), int(h * 0.53)):
        for x in range(w // 2 - int(h * 0.22), w // 2 + int(h * 0.22)):
            i = (y * w + x) * 3
            hi, lo = max(px[i:i + 3]), min(px[i:i + 3])
            mark += hi > 60 and (hi - lo) * 5 > hi
    return mark > 300 and lit(0.54, 0.66, w // 4, 3 * w // 4) > 150 \
        and lit(0, 0.38, 0, w, 2) + lit(0.68, 1, 0, w, 2) < 20


def screen_unlock(a, vm, tag=None, timeout=300):
    """NixOS with the passphrase: wait until Plymouth's prompt is on the screen, save it, type the passphrase on the
    VM's keyboard and save the screen 20 s later. Fails when no prompt is drawn in TIMEOUT seconds."""
    tag = tag or vm.name
    t0 = time.time()
    while not prompt_on_screen(vm):
        if time.time() - t0 > timeout:
            vm.screendump(os.path.join(a.logs, f"{a.kind}-{tag}-no-prompt.png"))
            raise Timeout(f"[{vm.name}] no passphrase prompt on the screen in {timeout}s")
        time.sleep(1)
    say(f"[{vm.name}] Plymouth's passphrase prompt is on the screen ({time.time() - t0:.0f}s)")
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{tag}-prompt.png"))
    time.sleep(1)
    vm.type_keys(D.LUKS_PASS)
    vm.key("ret")
    say(f"[{vm.name}] LUKS passphrase typed on the keyboard at Plymouth's prompt")
    time.sleep(20)
    vm.screendump(os.path.join(a.logs, f"{a.kind}-{tag}-typed.png"))


def unlocked(a, vm):
    """--tpm after the binding: the start that just reached a shell asked for no passphrase."""
    if a.kind == "L" and a.tpm and a.tpm_bound:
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
    if not a.sb:
        # the owner turns Secure Boot off in the firmware (keys kept): the slot stays, PCR 7 changes, and every start
        # from here on asks for the passphrase
        record(vm, "sb-state-bound", SB_STATE + "; mokutil --sb-state", ok=False)
        D.poweroff(vm)
        r = subprocess.run(["virt-fw-vars", "--input", os.path.join(vm.w, "vars.fd"), "--output",
                            os.path.join(vm.w, "vars.fd"), "--set-false", "SecureBootEnable"],
                           capture_output=True, text=True)
        say(f"[sb-off] SecureBootEnable off in the firmware (virt-fw-vars exit {r.returncode})")
        if r.returncode != 0:
            raise Timeout(f"[sb-off] virt-fw-vars failed: {r.stderr[-400:]}")
        a.tpm_bound = False
        vm = VM(a, "bootc-sb-off", vm.w)
        out = bootc_up(a, vm)
        if "SecureBoot efivar=1" in out:
            raise Timeout("[sb-off] Secure Boot is still on")
        rc, dump = record(vm, "tpm-slot-kept", f"cryptsetup luksDump /dev/disk/by-uuid/{LUKS_UUID} | grep -cE"
                          " 'systemd-tpm2'", ok=False)
        say("[sb-off] Secure Boot off after the binding: the passphrase was asked, and the TPM slot is still there")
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
                     " systemctl is-active rime-migrate-recover.service; systemctl --failed --no-legend --no-pager;"
                     " echo BOOT-MOUNT $(findmnt -no TARGET,SOURCE,FSTYPE,OPTIONS /boot); grep /boot /etc/fstab",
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


# What network() asks: the lab registry, or with --trust (no lab registry runs) GHCR's anonymous pull token for the
# published payload, the first request the move's download makes there
NETWORK_URL = "https://10.0.2.2:5000/v2/"
TRUST_NETWORK_URL = "https://ghcr.io/token?scope=repository:andrenijman/rime-os-nixos-payload:pull"


def network(vm):
    """The registry the move downloads from answers over TLS, checked by Python's default context with the guest's own
    CA store (the lab layer's), as the move's download checks it."""
    py = ("python3 -c 'import urllib.request; print(\"HTTP\", urllib.request.urlopen(\"" + NETWORK_URL + "\","
          " timeout=10).status)'")
    return record(vm, f"{vm.name}-network", f"ip -br addr; for i in $(seq 30); do {py} && break; sleep 2; done; {py}",
                  timeout=200)


def registry_requests(a):
    """Lines in lab-registry.py's request log so far that ask for the payload. The same registry serves the bootc
    image (the lab disks' origin), which an ordinary bootc update asks for on every machine."""
    try:
        with open(os.path.join(a.logs, "registry.log")) as f:
            return [ln for ln in f.read().splitlines() if "/v2/rime-os-nixos-payload/" in ln]
    except FileNotFoundError:
        return []


def bootc_records(vm, name):
    return record(vm, name, f"cat {STATE} 2>/dev/null || echo NO-RECORD; echo; cat {ATTEMPT} 2>/dev/null ||"
                  " echo NO-ATTEMPT; echo; mount -o ro,subvolid=5 /dev/disk/by-label/rime-root /mnt 2>/dev/null ||"
                  " mount -o ro,subvolid=5 \"$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//')\" /mnt;"
                  " btrfs subvolume list /mnt | head -n 30; G=/mnt/boot; [ -e $G/grub2/custom.cfg ] || G=/boot;"
                  " grep -nE '^### |source' $G/grub2/custom.cfg;"
                  " ls -la $G/grub2/ $G/rime 2>&1 | head -n 30; cat $G/grub2/rime-nixos.cfg 2>&1 |"
                  " head -n 40; umount /mnt; btrfs filesystem usage -b /var/home | head -n 12; echo DOWNLOAD-DIR;"
                  " ls -la /var/lib/rime/nixos-move/download 2>&1; echo END-DOWNLOAD-DIR", ok=False)


# The lab deployment's origin is an unresolvable name (the published image plus a test layer cannot carry the
# published signature), so the §27 trust gate holds a plain `rime update` before the move is even asked: measured on
# the first run, and asserted once per scenario by trust_gate_holds(). Every later bootc-side update passes
# --allow-unverified, which skips only that gate; the halt, the ramp and the move's own checks still run.
UPDATE = "rime update --allow-unverified"


def trust_gate_holds(vm, strict=True):
    """A plain `rime update` on an image whose signature cannot be checked stops before the move: no attempt. Not
    strict (--trust): the image is one CI built and signed from a branch, and what the gate says is only recorded."""
    rc, out = record(vm, "trust-gate-holds", "rime update 2>&1 | tail -n 3; echo EXIT=${PIPESTATUS[0]};"
                     " ls /var/lib/rime/nixos-move/attempt.json /var/lib/rime/nixos-bridge/state.json 2>&1",
                     timeout=600, ok=False)
    if not strict:
        say(f"[{vm.name}] the trust gate on a branch image: recorded, not asserted (--trust)")
        return
    if "EXIT=1" not in out or "No such file" not in out or out.count("No such file") != 2:
        raise Timeout("[bootc1] an unverifiable image did not stop rime update before the move")
    say(f"[{vm.name}] the trust gate holds the update and the move is never asked")


UNTIL = os.environ.get("UNTIL", "2027-01-14")   # sunset.sh's bootc_until in the lab gate; step_run passes it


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


def lab_console(vm, tty0_last=None, extra=(), ignore_serial=None):
    """Lab only: console=ttyS0 for the moved system (host.toml [boot] kernel_params, kept by every later generation,
    and the menu file rime-boot already wrote), so this driver can log in on the serial port.

    The last console= is the kernel's /dev/console, where systemd writes its status and Plymouth looks for its
    display. A and the TPM disk: ttyS0 last, so the status lines this driver times its cuts by are on the serial port.
    The passphrase disk: tty0 last, as on a laptop with no serial port, so Plymouth asks on the screen and the
    keyboard answers it (console-probe measured the other order). With any console=ttyS0 Plymouth shows its text
    view, not the splash (console-probe: the prompt was a line of text in both orders), so the passphrase disk also
    gets plymouth.ignore-serial-consoles, as nix/tests/seamless-boot.nix does: Plymouth then draws its splash and
    asks there, as on a laptop. EXTRA: more words for the menu file only."""
    if tty0_last is None:
        tty0_last = passphrase(vm.a)
    if ignore_serial is None:
        ignore_serial = passphrase(vm.a)
    words = ["console=ttyS0,115200", "console=tty0"] if tty0_last else ["console=tty0", "console=ttyS0,115200"]
    if ignore_serial:
        words.append("plymouth.ignore-serial-consoles")
    params = ", ".join(f'"{x}"' for x in words)
    suffix = " " + " ".join(words + list(extra))
    record(vm, "lab-console", r"""set -e; mount -o subvolid=5 /dev/disk/by-label/rime-root /mnt
H=/mnt/@nixos/var/lib/rime/host.toml; [ -e /root/host.toml.before ] || cp $H /root/host.toml.before
python3 - $H <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
s = re.sub(r'"(console=[^"]*|plymouth.ignore-serial-consoles)", ?', '', s)
s = re.sub(r', ?"(console=[^"]*|plymouth.ignore-serial-consoles)"', '', s)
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
# an encrypted install mounts /boot ro (bootc's fstab line): writable for this lab edit only, then ro again
# (on topology A the file is reached through /mnt, and ostree's own ro /boot is left alone)
R=; if [ "${M#/boot/}" != "$M" ] && findmnt -no OPTIONS /boot | grep -qE '^ro(,|$)'; then mount -o remount,rw /boot; R=1; fi
sed -i -E -e 's/ (console=(tty0|ttyS0,115200)|plymouth.ignore-serial-consoles)//g' -e 's/^(\s*linux .*)$/\1__SUFFIX__/' $M
test "$(grep -cE '^\s*linux .*__LAST__$' $M)" = "$n"; grep -nE '^\s*linux ' $M; sync; umount /mnt
[ -z "$R" ] || { mount -o remount,ro /boot; findmnt -no OPTIONS /boot | grep -qE '^ro(,|$)'; }"""
           .replace("__PARAMS__", params).replace("__SUFFIX__", suffix)
           .replace("__LAST__", re.escape(suffix.split()[-1])), ok=True)


# The fallback's count (B1): EFI/rime/boot.env on the ESP the loader started from (LoaderDevicePartUUID), read-only.
ESP_ENV = ("u=$(tail -c +5 /sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f |"
           " tr -d '\\000' | tr A-Z a-z); d=$(readlink -f /dev/disk/by-partuuid/$u); echo loader-partuuid=$u dev=$d;"
           " findmnt -rno TARGET,OPTIONS -S \"$d\"; m=$(findmnt -rno TARGET -S \"$d\" | head -n1); r=;"
           " if [ -z \"$m\" ]; then mkdir -p /run/esp-ro; mount -o ro \"$d\" /run/esp-ro && m=/run/esp-ro r=1; fi;"
           " tr -d '#' < \"$m\"/EFI/rime/boot.env | sed 's/^/ENV /'; [ -z \"$r\" ] || umount /run/esp-ro")


# console-probe only: the count back to armed on the loader's ESP, so the next NixOS start is a first start again.
RESET_ENV = ("set -e; u=$(tail -c +5 /sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
             " | tr -d '\\000' | tr A-Z a-z); d=$(readlink -f /dev/disk/by-partuuid/$u); m=$(findmnt -rno TARGET -S \"$d\""
             " | head -n1); r=; if [ -z \"$m\" ]; then mkdir -p /run/esp-rw; mount \"$d\" /run/esp-rw; m=/run/esp-rw; r=1; fi;"
             " grub2-editenv \"$m\"/EFI/rime/boot.env set rime_move=armed rime_boot_ok=0; tr -d '#' < \"$m\"/EFI/rime/boot.env;"
             " [ -z \"$r\" ] || umount /run/esp-rw")


def esp_env(vm, name):
    """{name: value} of the loader ESP's EFI/rime/boot.env, as this boot left it."""
    rc, out = record(vm, name, ESP_ENV, ok=False)
    return dict(re.findall(r"^ENV (\w+)=(\S*)", out, re.M))


def nixos_up(a, vm, name, hidden_ok=False):
    """Up to the serial login. The first NixOS boot draws GRUB's menu; once rime-boot-good has blessed a boot the
    menu is hidden and GRUB boots the default without drawing it (hidden_ok: an empty menu is then the answer)."""
    if passphrase(a):
        # the serial port is quiet until the login prompt (tty0 is /dev/console): the prompt on the screen is the
        # first sign; a hidden menu prints nothing at all
        if not hidden_ok:
            vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
        screen_unlock(a, vm)
        menu = grub_menu(vm, name)
    else:
        vm.expect(r"Booting `" + (r"|Reached target" if hidden_ok else ""), 600, fail=FAIL_BOOT)
        menu = grub_menu(vm, name)
    if hidden_ok and not menu:
        say(f"[{name}] GRUB drew no menu (hidden after a blessed boot)")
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
    trust_gate_holds(vm, strict=not a.trust)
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
    m = list(re.finditer(r"^DOWNLOAD-DIR\n(.*?)^END-DOWNLOAD-DIR", rec, re.M | re.S))
    dl = m[-1].group(1) if m else ""
    if "No such file or directory" not in dl:
        raise Timeout(f"[bootc1] the download (/var/lib/rime/nixos-move/download) was not removed: {dl.strip()!r}")
    # H2: a file the user saves after the move was installed and before the restart reaches NixOS (the resync)
    after = f"saved after the start {time.time():.0f}"
    record(vm, "after-start-file", f"runuser -u {USER} -- sh -c 'printf \"%s\\n\" \"{after}\" > ~/after-start.txt';"
           f" cat /var/home/{USER}/after-start.txt", ok=True)
    if not a.trust:   # a published payload built before the resync has none (sunset.sh TRUST_PAYLOAD)
        with open(os.path.join(w, "after-start.expected"), "w") as f:
            f.write(after + "\n")
    record(vm, "guard", "rime update; echo rc=$?; rime rollback; echo rc=$?", ok=False)
    if a.scenario == "console-probe":
        console_probe(a, w, vm)
        return
    lab_console(vm)
    D.poweroff(vm)
    if a.scenario == "sb-off":
        return
    if a.scenario == "back-nixos":
        back_from_nixos(a, w)
        return
    after_move(a, w)


def console_probe(a, w, vm):
    """Three NixOS starts on the moved passphrase disk, Plymouth on in all: ttyS0 last (the order the lab used before
    this run), tty0 last, then ttyS0 last with plymouth.ignore-serial-consoles. Each: the screen 30 s after GRUB, then
    up to 180 s for the prompt on the screen, the passphrase typed, and up to 300 s for the serial login. The count
    the first start used is set back between them (lab only), so both are NixOS's first start."""
    results = []
    for tag, last, ign in (("ttyS0-last", False, False), ("tty0-last", True, False), ("ttyS0-last-ignore", False, True)):
        lab_console(vm, tty0_last=last, ignore_serial=ign)
        record(vm, f"{tag}-env", RESET_ENV, ok=True)
        D.poweroff(vm)
        vm = VM(a, f"nixos-{tag}", w)
        vm.expect(r"Booting `", 600, fail=FAIL_BOOT)
        grub_menu(vm, vm.name)
        time.sleep(30)
        vm.screendump(os.path.join(a.logs, f"{a.kind}-{tag}-t30.png"))
        try:
            screen_unlock(a, vm, tag=tag, timeout=180)
            asked = True
        except Timeout as e:
            say(str(e))
            asked = False
            vm.type_keys(D.LUKS_PASS)
            vm.key("ret")
            say(f"[{vm.name}] the passphrase typed anyway (no prompt seen on the screen)")
        try:
            vm.expect(r"login: ", 300, fail=FAIL_BOOT)
            up = True
        except Timeout as e:
            say(str(e))
            up = False
        vm.screendump(os.path.join(a.logs, f"{a.kind}-{tag}-end.png"))
        results.append((tag, asked, up))
        say(f"CONSOLE-PROBE {tag}: prompt on the screen={asked}, serial login after the keyboard={up}")
        cut(vm)
        vm = VM(a, f"old-{tag}", w)
        pick_old(vm)
        bootc_up(a, vm)
    D.poweroff(vm)
    for tag, asked, up in results:
        say(f"CONSOLE-PROBE {tag}: prompt={asked} up={up}")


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
    expected = os.path.join(w, "after-start.expected")
    if os.path.exists(expected):
        with open(expected) as f:
            want = f.read().strip()
        rc, rs = record(vm, "nixos1-resync", "cat ~/after-start.txt; sudo -n cat /var/lib/rime/nixos-bridge/resync.json;"
                        " echo; systemctl show -p Result -p ExecMainStartTimestampMonotonic"
                        " -p ExecMainExitTimestampMonotonic rime-migrate-resync.service; journalctl -b -o cat"
                        " -u rime-migrate-resync.service | tail -n 5", ok=False)
        if want not in rs or "Result=success" not in rs or '"copied"' not in rs:
            raise Timeout("[nixos1] the file saved after the start did not reach NixOS (rime-migrate-resync)")
        say("[nixos1] the file saved on the old system after the start is in the NixOS home (resync)")
    vm.send("exit\n")
    greeter_login(a, vm, "last-user=alex" in out)
    nixos_root(vm)
    # H3: the login at the greeter is what blessed this start
    rc, bl = record(vm, "nixos1-login-blessed", "for i in $(seq 120); do [ -e /var/lib/rime/nixos-bridge/first-login.json ]"
                    " && break; sleep 1; done; systemctl cat rime-boot-good.service | grep -E 'Condition|RequiresMounts';"
                    " cat /var/lib/rime/nixos-bridge/first-login.json; echo; for i in"
                    " $(seq 60); do [ \"$(systemctl show -P ActiveState rime-boot-good.service)\" = activating ] ||"
                    " break; sleep 1; done; systemctl show -p Result -p ActiveState rime-migrate-first-login.service"
                    " rime-boot-good.service; " + ESP_ENV + f"; runuser -u {USER} -- sh -c 'echo written on NixOS >"
                    " ~/written-on-nixos.txt'", timeout=200, ok=False)
    env = dict(re.findall(r"^ENV (\w+)=(\S*)", bl, re.M))
    # --trust: a published payload built before first-login blesses at multi-user.target, as before H3
    if ('"service": "greetd"' not in bl and not a.trust) or env.get("rime_boot_ok") != "1":
        raise Timeout(f"[nixos1] the greeter login did not bless the start: first-login {'greetd' in bl}, {env}")
    if a.trust:   # a published payload built before the login blessing blesses at multi-user.target, as it always did
        say("[nixos1] rime-boot-good blessed the start (rime_boot_ok=1); first-login.json not asserted (--trust)")
    else:
        say("[nixos1] first-login.json recorded the greeter login, and rime-boot-good blessed the start after it")
    record(vm, "nixos-rime-update-check", "rime update --check 2>&1 | tail -n 30; echo EXIT=$?", timeout=900, ok=False)
    rc, out = record(vm, "nixos-rime-update", "rime update 2>&1 | grep -v 'Downloading…' | tail -n 80;"
                     " echo EXIT=${PIPESTATUS[0]}", timeout=5400, ok=False)
    rc, gens = record(vm, "nixos-generations", "readlink /run/current-system; ls -la /nix/var/nix/profiles/ | tail -n 8;"
                      " grep -nE 'menuentry' /boot/grub2/rime-nixos.cfg | head", ok=False)
    links = dict(re.findall(r"(system-\d+)-link -> (/nix/store/\S+)", gens))
    # --trust: the published payload can be the newest release, and then there is nothing to update to or roll back from
    current = a.trust and len(links) == 1 and "EXIT=0" in out
    if len(links) < 2 and not current:
        raise Timeout(f"[nixos1] rime update made no new generation: {sorted(links)}")
    newest = max(links, key=lambda k: int(k.split("-")[1]))
    older = newest if current else max((k for k in links if k != newest), key=lambda k: int(k.split("-")[1]))
    if current:
        say("[nixos1] the payload is the newest release: rime update had nothing to install, so no update or rollback ran")
    D.poweroff(vm)
    # the new generation boots, then `rime rollback` makes the older one the default and it boots
    for name, want, then in ((("nixos2", newest, "rime rollback 2>&1 | tail -n 8; echo EXIT=${PIPESTATUS[0]}"),)
                             if not current else ()) + (("nixos3", older, None),):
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
        elif os.path.exists(os.path.join(w, "after-start.expected")):
            # H2: a file the old home has and this one lacks (deleted here) stops finish from deleting the old home
            rc, out = record(vm, f"{name}-finish-refuses", f"rm /var/home/{USER}/after-start.txt; rime migrate finish"
                             " --dry-run 2>&1 | tail -n 30; echo EXIT=${PIPESTATUS[0]}; rime migrate finish --dry-run"
                             " --discard-unsynced 2>&1 | grep -c old-home-not-carried", timeout=900, ok=False)
            # the output lines only: the echoed command names the file and the refusal too
            if not re.search(r"REFUSED \[old-home-not-carried\] .*/after-start\.txt", out) \
                    or not re.search(r"^EXIT=3$", out, re.M):
                raise Timeout(f"[{name}] finish does not refuse an old home holding a file this one lacks")
            if not re.search(r"^0\s*$", out, re.M):
                raise Timeout(f"[{name}] --discard-unsynced did not drop the refusal")
            say(f"[{name}] finish refuses [old-home-not-carried] naming the file; --discard-unsynced drops it")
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
    # H3: the supported way back, from the old system picked in the menu; what NixOS wrote stays in @home
    rc, out = record(vm, "back-old", "rime migrate back; echo EXIT=$?; rime migrate back --yes 2>&1 | tail -n 20;"
                     " echo EXIT=${PIPESTATUS[0]}", timeout=900, ok=False)
    if "EXIT=0" not in out.split("rime migrate back --yes")[-1] or "rime migrate cleanup" not in out:
        raise Timeout("[back] rime migrate back --yes did not take the move back")
    taken_back(vm, "back")
    D.poweroff(vm)
    vm = VM(a, "back-again", w)
    title = booting(vm, "back-again")
    if "ostree" not in title:
        raise Timeout(f"[back-again] after the way back the start is not the old system: {title!r}")
    bootc_up(a, vm)
    cleanup(vm, "back-again")
    D.poweroff(vm)


def taken_back(vm, name):
    """The move taken back by `rime migrate back`: the record says so and rolled back, rime update is allowed again,
    the NixOS menu file is gone, and the file the user wrote on NixOS is still in @home."""
    rc, out = record(vm, f"{name}-taken-back", f"cat {STATE}; echo; ls /var/lib/rime/nixos-bridge; rime update --check"
                     " 2>&1 | tail -n 5; mount -o ro,subvolid=5 /dev/disk/by-label/rime-root /mnt 2>/dev/null ||"
                     " mount -o ro,subvolid=5 \"$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//')\" /mnt;"
                     f" cat /mnt/@home/{USER}/written-on-nixos.txt; G=/mnt/boot; [ -e $G/grub2/custom.cfg ] || G=/boot;"
                     " echo GRUB-DIR; ls -1 $G/grub2; umount /mnt", ok=False)
    if "rime migrate back" not in out or '"rolled back"' not in out:
        raise Timeout(f"[{name}] the start record does not say the move was taken back by rime migrate back")
    if "written on NixOS" not in out:
        raise Timeout(f"[{name}] the file written on NixOS is not in @home after the way back")
    if "nixos-migration-started" in out or "back-request.json" in out:
        raise Timeout(f"[{name}] rime update is still refused, or the request to go back was left behind")
    listing = out.rsplit("GRUB-DIR", 1)[-1]
    if "grub.cfg" not in listing or re.search(r"^rime-nixos\.cfg$", listing, re.M):
        raise Timeout(f"[{name}] the boot directory was not listed, or the NixOS menu file is still there")
    say(f"[{name}] taken back: the old system updates again, and @home kept what was written on NixOS")


def cleanup(vm, name):
    """rime migrate cleanup: a plan first, then the kept subvolumes deleted and verified gone."""
    rc, out = record(vm, f"{name}-cleanup", "rime migrate cleanup 2>&1 | tail -n 12; rime migrate cleanup --yes 2>&1 |"
                     " tail -n 12; echo EXIT=${PIPESTATUS[0]}; mount -o ro,subvolid=5 /dev/disk/by-label/rime-root /mnt"
                     " 2>/dev/null || mount -o ro,subvolid=5 \"$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//')\" /mnt;"
                     f" btrfs subvolume list /mnt; umount /mnt; cat {STATE}", timeout=900, ok=False)
    if "EXIT=0" not in out or re.search(r"path @(nixos|nix|home|pre-nixos)$", out, re.M) or '"cleaned"' not in out:
        raise Timeout(f"[{name}] rime migrate cleanup did not delete the kept subvolumes")
    say(f"[{name}] rime migrate cleanup deleted the kept subvolumes")


def back_from_nixos(a, w):
    """H3 from NixOS: log in, write a file, `rime migrate back --yes`; the next start is the old system with no key
    pressed, which takes the move back at boot keeping @home."""
    vm = VM(a, "nixos1", w)
    nixos_up(a, vm, "nixos1")
    vm.login()
    out = nixos_checks(a, vm, "nixos1-checks")
    vm.send("exit\n")
    greeter_login(a, vm, "last-user=alex" in out)
    nixos_root(vm)
    rc, out = record(vm, "nixos-back", f"runuser -u {USER} -- sh -c 'echo written on NixOS > ~/written-on-nixos.txt';"
                     " rime migrate back; echo EXIT=$?; rime migrate back --yes 2>&1 | tail -n 20;"
                     " echo EXIT=${PIPESTATUS[0]}; ls -1 /boot/grub2", timeout=900, ok=False)
    if not re.search(r"^rime-nixos\.cfg\.back$", out, re.M) or "EXIT=0" not in out.split("--yes")[-1]:
        raise Timeout("[nixos1] rime migrate back --yes did not move the NixOS menu file aside")
    D.poweroff(vm)
    vm = VM(a, "old", w)
    title = booting(vm, "old")
    if "ostree" not in title:
        raise Timeout(f"[old] after rime migrate back the start is not the old system: {title!r}")
    bootc_up(a, vm)
    props, out = recover_unit(vm, "recover-back")
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[old] rime-migrate-recover.service did not finish cleanly: {props}")
    taken_back(vm, "old")
    cleanup(vm, "old")
    D.poweroff(vm)


def scenario_no_login(a):
    """H3: NixOS reaches multi-user.target but nobody logs in (--greeter: the greeter is up and nobody uses it; masked:
    it never comes up). Two such starts, then the old system with no key pressed, which takes the move back. With
    big-home, 500 000 files in the home first: the resync before the greeter and recover at the fallback are timed."""
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    if a.scenario == "big-home":
        record(vm, "seed-500k", f"runuser -u {USER} -- python3 -c 'import os; h = os.path.expanduser(\"~/many\");"
               " [os.makedirs(os.path.join(h, str(d)), exist_ok=True) for d in range(500)];"
               " [open(os.path.join(h, str(i % 500), str(i)), \"w\").close() for i in range(500000)]'; find"
               f" /var/home/{USER}/many -type f | wc -l", timeout=1800, ok=True)
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out or "fallback armed" not in out:
        raise Timeout(f"[bootc1] rime update did not install the move with the fallback armed (exit {rc})")
    if a.scenario == "big-home":
        record(vm, "after-start-500k", f"runuser -u {USER} -- sh -c 'echo after > ~/many/0/after-start'", ok=True)
    lab_console(vm, extra=["systemd.mask=greetd.service"] if a.scenario == "no-greeter" else [])
    D.poweroff(vm)
    for i in (1, 2):
        name = f"nixos-nologin{i}"
        vm = VM(a, name, w)
        nixos_up(a, vm, name)
        vm.login()
        nixos_root(vm)
        rc, out = record(vm, f"{name}-state", "for i in $(seq 90); do systemctl is-active -q greetd && break; sleep 1;"
                         " done; echo greetd=$(systemctl is-active greetd); echo first-login=$(ls"
                         " /var/lib/rime/nixos-bridge/first-login.json 2>&1); systemctl show -p ActiveState -p Result"
                         " rime-migrate-first-login.service rime-boot-good.service rime-migrate-resync.service;"
                         " systemctl show -p ExecMainStartTimestampMonotonic -p ExecMainExitTimestampMonotonic"
                         " rime-migrate-resync.service; journalctl -b -o cat -u rime-migrate-resync.service | tail -n 4;"
                         f" ls /var/home/{USER}/many/0/after-start 2>&1; " + ESP_ENV, timeout=300, ok=False)
        env = dict(re.findall(r"^ENV (\w+)=(\S*)", out, re.M))
        want_greetd = "greetd=inactive" if a.scenario == "no-greeter" else "greetd=active"
        fl = re.findall(r"^first-login=(.*)$", out, re.M)
        if want_greetd not in out or not fl or "No such file" not in fl[-1]:
            raise Timeout(f"[{name}] not a NixOS start with {want_greetd} and nobody logged in")
        if a.scenario == "big-home" and not re.search(rf"^/var/home/{USER}/many/0/after-start$", out, re.M):
            raise Timeout(f"[{name}] the file saved after the start, among 500 000, did not reach NixOS (resync)")
        if env.get("rime_boot_ok") == "1" or env.get("rime_move") != ("tried1" if i == 1 else "tried2"):
            raise Timeout(f"[{name}] a start nobody logged in to was blessed, or the count is off: {env}")
        t = re.findall(r"ExecMain(Start|Exit)TimestampMonotonic=(\d+)", out)
        if len(t) == 2 and int(t[1][1]) >= int(t[0][1]) > 0:
            say(f"[{name}] rime-migrate-resync ran {(int(t[1][1]) - int(t[0][1])) / 1e6:.1f} s before the greeter")
        say(f"[{name}] multi-user.target with nobody logged in: not blessed ({env.get('rime_move')})")
        D.poweroff(vm)
    vm = VM(a, "fallback", w)
    title = booting(vm, "fallback")
    if "ostree" not in title:
        raise Timeout(f"[fallback] the third start is not the old system: {title!r}")
    bootc_up(a, vm)
    props, out = recover_unit(vm, "recover")
    record(vm, "recover-timing", "systemctl show -p ExecMainStartTimestampMonotonic -p ExecMainExitTimestampMonotonic"
           " rime-migrate-recover.service", ok=False)
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[fallback] rime-migrate-recover.service did not finish cleanly: {props}")
    rc2, rec = bootc_records(vm, "after-recover")
    if '"rolled back"' not in rec or "nixos-migration-started" in out or "were kept" not in rec:
        raise Timeout("[fallback] the move was not taken back after two starts nobody logged in to")
    if not all(re.search(rf"path {v}$", rec, re.M) for v in ("@nixos", "@nix", "@home")):
        raise Timeout("[fallback] a NixOS that reached multi-user.target lost a subvolume at the take-back")
    env = esp_env(vm, "fallback-boot-env")
    if env.get("rime_move") != "fellback":
        raise Timeout(f"[fallback] the count is not fellback: {env}")
    say("[fallback] two NixOS starts nobody logged in to: the old system took the move back")
    D.poweroff(vm)


def scenario_separate_fs(a):
    """H4: a filesystem of its own mounted under /var/home is refused before anything is written."""
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    network(vm)
    record(vm, "separate-fs", f"set -e; truncate -s 256M /var/tmp/sep.img; mkfs.ext4 -q /var/tmp/sep.img;"
           f" mkdir -p /var/home/{USER}/data; mount -o loop /var/tmp/sep.img /var/home/{USER}/data;"
           f" findmnt /var/home/{USER}/data", ok=True)
    rc, out = run_update(vm, "rime-update-refused")
    if "REFUSED [separate-filesystem]" not in out:
        raise Timeout("[bootc1] a filesystem mounted under /var/home was not refused by name")
    rc2, rec = bootc_records(vm, "after-refusal")
    # NO-RECORD ends its output line (the shell's OSC 3008 context can precede it); in the echoed command a ; follows
    if not re.search(r"NO-RECORD$", rec, re.M) or re.search(r"path @(nixos|nix|home|pre-nixos)$", rec, re.M):
        raise Timeout("[bootc1] the refusal left a start record or a subvolume behind")
    say("[bootc1] refused [separate-filesystem] with nothing written")
    # M8: a root btrfs on LVM. Not this guest's own root (that would need a disk builder of its own): an image file
    # laid out as a bootc root on LVM, read by `check --disk`, which takes an image file's layout as the disk's own.
    rc, out = record(vm, "lvm-root", "set -e; truncate -s 1200M /var/tmp/lvm.img; printf 'label: gpt\\n,100M,U\\n,,L\\n'"
                     " | sfdisk -q /var/tmp/lvm.img; L=$(losetup -fP --show /var/tmp/lvm.img); mkfs.vfat ${L}p1 >/dev/null;"
                     " pvcreate -q ${L}p2; vgcreate -q sunsetlab ${L}p2; lvcreate -q -y -l 100%FREE -n root sunsetlab;"
                     " mkfs.btrfs -q /dev/sunsetlab/root; mkdir -p /run/lvmtop; mount /dev/sunsetlab/root /run/lvmtop;"
                     " mkdir -p /run/lvmtop/ostree/deploy/default/var/home/alex; umount /run/lvmtop; lsblk -o NAME,TYPE,FSTYPE $L;"
                     " set +e; rime migrate check --disk $L 2>&1 | tail -n 30; echo CHECK-EXIT=${PIPESTATUS[0]};"
                     " vgchange -q -an sunsetlab; losetup -d $L; rm -f /var/tmp/lvm.img", timeout=600, ok=False)
    if "root-lvm" not in out or "CHECK-EXIT=0" in out:
        raise Timeout("[bootc1] check --disk did not refuse a root btrfs on LVM by name (root-lvm)")
    say("[bootc1] a root btrfs on LVM is refused as root-lvm")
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
    if not re.search(r"NO-RECORD$", rec, re.M) or '"refused"' not in rec:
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
    at = {"early": r"== install closure", "mid": r"first activation rc=\d+", "late": r"== fsck gate after",
          # M2: right after everything is synced, before the commit write; and right after the commit write
          "synced": r"synced: everything the new system needs", "committed": r"Secure Boot: the \d+ kernel"}[mode]
    vm.send(UPDATE + " 2>&1 | tee /var/log/sunset-update.log\n")
    vm.expect(at, 5400, fail=r"REFUSED \[|did not run")
    if mode == "early":
        time.sleep(20)   # inside the closure unpack
    say(f"[{vm.name}] {at!r} seen: cutting the power (SIGKILL qemu)")
    if mode == "early":
        vm, deleted = cut_and_recover(a, vm, w, mode)
        D.poweroff(vm)
        return
    if mode == "synced":
        vm, deleted = cut_and_recover(a, vm, w, mode)
        if deleted != ["@home", "@nix", "@nixos", "@pre-nixos"]:
            raise Timeout(f"[cut-synced] recover did not delete all four subvolumes the start made: {deleted}")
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
    vm.expect(r"Booting `[^']*'", 600, fail=FAIL_BOOT)   # the whole title (see booting)
    grub_menu(vm, "after-cut")
    if passphrase(a):
        # the moved system exactly as the move left it (no lab_console yet): Plymouth asks on the screen
        screen_unlock(a, vm)
    booting = re.search(r"Booting `([^']*)'", vm.buf.decode("utf-8", "replace"))
    say(f"[after-cut] GRUB boots {booting.group(1) if booting else '?'}")
    if not booting or "Rime" not in booting.group(1) or "ostree" in booting.group(1):
        raise Timeout("[cut-late] past the commit point GRUB does not boot the NixOS entry")
    time.sleep(150)
    vm.screendump(os.path.join(a.logs, "cut-late-nixos.png"))
    vm.qmp("system_powerdown")
    # the greeter holds the power key (RIME_GREET_POWER_KEY): a press opens its menu with Cancel focused, and Up then
    # Enter is Shut Down, as nix/tests/greet-power-key.nix presses it. A greeter without the menu is off by now.
    time.sleep(8)
    if vm.p.poll() is None:
        vm.screendump(os.path.join(a.logs, "cut-late-power-menu.png"))
        vm.key("up")
        time.sleep(1)
        vm.key("ret")
    vm.wait_off(300)
    # the old system, from the menu: recover refuses by name and removes nothing; the bootc verbs stay refused
    vm = VM(a, "old-after-cut", w)
    pick_old(vm)
    bootc_up(a, vm)
    # M3: past the commit point the move stands. Nobody logged in at the NixOS start after the cut, so it counted
    # (tried1), this pick of the old system counted too (tried2) and is given back (tried1); recover completes the
    # record (done, completed_after_cut) and removes nothing, and no unit fails at every start
    props, out = recover_unit(vm, "recover-completes")
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[cut-{mode}] recover did not finish cleanly past the commit point: {props}")
    env = esp_env(vm, "old-after-cut-boot-env")
    if env.get("rime_move") != "tried1":
        raise Timeout(f"[cut-{mode}] the old system picked from the menu was not given back: {env}")
    rc2, rec = bootc_records(vm, "after-cut-records")
    if not re.search(r"path @nixos$", rec, re.M) or '"completed_after_cut"' not in rec:
        raise Timeout(f"[cut-{mode}] recover removed the NixOS system, or did not complete its record")
    # rime-nixos-move status, and the verb guard's text under `rime update --check` (its REFUSED line is above tail -n 5)
    if "has already started; restart into it" not in out or "its ostree entries are your way back" not in out:
        raise Timeout(f"[cut-{mode}] the old system updates on bootc over a move that stands")
    lab_console(vm)
    D.poweroff(vm)
    # then the whole NixOS half, as after a finished move
    after_move(a, w, resumed=True)


def booting(vm, name):
    """The entry GRUB boots at this start, with no key pressed."""
    # the whole title, closing quote included: the serial line can arrive in two reads (a KVM row read '?')
    vm.expect(r"Booting `[^']*'", 600, fail=r"Kernel panic")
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
# topology A keeps /boot in the btrfs root; the LUKS layout has it on its own partition, mounted at /boot
G=/mnt/boot/grub2; [ -e $G/rime-nixos.cfg ] || G=/boot/grub2
M=$G/rime-nixos.cfg; n=$(grep -cE '^\s*linux ' $M)
# an encrypted install mounts /boot ro (bootc's fstab line): writable for this lab edit only, then ro again
# (on topology A the file is reached through /mnt, and ostree's own ro /boot is left alone)
R=; if [ "${M#/boot/}" != "$M" ] && findmnt -no OPTIONS /boot | grep -qE '^ro(,|$)'; then mount -o remount,rw /boot; R=1; fi
sed -i -E 's/^(\s*linux .*)$/\1 systemd.unit=emergency.target/' $M
test "$(grep -cE '^\s*linux .*systemd.unit=emergency.target' $M)" = "$n"
C=$G/custom.cfg; grep -nE '^### ' $C
""" + (r"""python3 - $C <<'PY'
import re, sys
p = sys.argv[1]; s = open(p).read()
s2, k = re.subn(r"### BEGIN rime-migrate-fallback-apply ###\n.*?### END rime-migrate-fallback-apply ###\n", "", s, flags=re.S)
assert k == 1, k
open(p, "w").write(s2)
PY
grep -nE '^### ' $C
""" if strip_apply else "") + "sync; umount /mnt\n" + r"""[ -z "$R" ] || { mount -o remount,ro /boot; findmnt -no OPTIONS /boot | grep -qE '^ro(,|$)'; }""", ok=True)


EMERGENCY = r"emergency mode|Emergency Mode|emergency\.target|Cannot open access to console|root account is locked"


def picked_old_is_given_back(a, w, want):
    """B1: the old system picked from the menu while the count runs. GRUB counted that start; recover must give it
    back, so boot.env reads WANT (the count before this start) and nothing is taken back."""
    vm = VM(a, "picked-old", w)
    pick_old(vm)
    bootc_up(a, vm)
    props, out = recover_unit(vm, "picked-old-recover")
    # when each ran: recover reads the ESP read-only, and bootloader-update.service mounts it read-write at boot
    record(vm, "picked-old-esp-order", "systemctl show -p Id -p Result -p ExecMainStartTimestampMonotonic"
           " -p ExecMainExitTimestampMonotonic bootloader-update.service rime-migrate-recover.service", ok=False)
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[picked-old] rime-migrate-recover.service did not finish cleanly: {props}")
    env = esp_env(vm, "picked-old-boot-env")
    if env.get("rime_move") != want or f"count goes back to {want}" not in out:
        raise Timeout(f"[picked-old] the start of the old system picked from the menu was not given back: {env}")
    rc, rec = bootc_records(vm, "picked-old-records")
    if '"rolled back"' in rec or not re.search(r"path @nixos$", rec, re.M):
        raise Timeout("[picked-old] a start of the old system picked from the menu took the move back")
    say(f"[picked-old] GRUB counted the start and recover gave it back: rime_move={want}")
    D.poweroff(vm)


def scenario_first_boot_fails(a):
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    if a.trace_recover:
        # lab diagnosis: what rime-migrate-recover sees when it starts (the ESP in lsblk, the loader's PARTUUID, the
        # bridge's own mount and its error). It found "would change RO state" (2026-12-15); being an ExecStartPre it
        # also delays recover, which can hide a race of that kind.
        record(vm, "trace-recover", r"""set -e; install -d /usr/local/bin /etc/systemd/system/rime-migrate-recover.service.d
cat > /usr/local/bin/rime-recover-trace <<'SH'
#!/bin/sh
echo "TRACE uptime=$(cut -d' ' -f1 /proc/uptime)"
lsblk -J -b -l -p -o NAME,TYPE,FSTYPE,PARTTYPE,PARTUUID,MOUNTPOINTS | tr -d '\n '; echo
echo "TRACE loader=$(tail -c +5 /sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f | tr -d '\000')"
udevadm info /dev/vda1 | grep -E 'ID_PART_ENTRY_(TYPE|UUID)|ID_FS_TYPE|USEC_INITIALIZED' | sed 's/^/TRACE /'
python3 - <<'PY' 2>&1 | sed 's/^/TRACE /'
import importlib.machinery as m, importlib.util as u, os
l = m.SourceFileLoader("b", "/usr/libexec/rime-migrate"); B = u.module_from_spec(u.spec_from_loader("b", l)); l.exec_module(B)
real = B.run
def run(cmd, **k):
    r = real(cmd, **k)
    if cmd and cmd[0] in ("mount", "umount"):
        print("run", cmd, "rc", r.returncode, "out", (r.stdout or "")[-300:], "err", (getattr(r, "stderr", "") or "")[-300:])
    return r
B.run = run
print("lsmod", [x.split()[0] for x in open("/proc/modules") if x.split()[0] in ("vfat", "fat", "nls_cp437", "nls_ascii", "nls_utf8", "nls_iso8859_1")])
d = B.loader_esp(); print("esp", d and d.get("name"))
mm = B.Mounts(); p = mm.ro(d["name"], "vfat") if d else None; print("mounted", p)
if p:
    print("files", os.listdir(p)); q = B.find_ci(p, "/".join(B.BOOT_ENV_REL)); print("env", q)
    print("parsed", B.parse_envblock(open(q, "rb").read()) if q else None)
mm.close()
print("state", B.fallback_state())
PY
exit 0
SH
chmod 755 /usr/local/bin/rime-recover-trace; restorecon -v /usr/local/bin/rime-recover-trace
printf '[Service]\nExecStartPre=/usr/local/bin/rime-recover-trace\n' > /etc/systemd/system/rime-migrate-recover.service.d/trace.conf
systemctl daemon-reload; /usr/local/bin/rime-recover-trace""", ok=True)
    # lab only: once the serial getty owns the console systemd prints no more unit status there, so recover's
    # Finished line never reaches the serial port when the take-back ends after the login prompt (2026-12-16).
    # This drop-in writes a line of its own the moment the unit stops, which is when the cut below comes.
    record(vm, "recover-marker", r"""set -e; install -d /etc/systemd/system/rime-migrate-recover.service.d
printf '[Service]\nExecStopPost=/bin/sh -c "echo RIME-RECOVER-STOPPED result=$$SERVICE_RESULT > /dev/ttyS0"\n' \
  > /etc/systemd/system/rime-migrate-recover.service.d/lab-marker.conf
systemctl daemon-reload; systemctl show -P ExecStopPost rime-migrate-recover.service""", ok=True)
    if a.mutant == "no-commit":
        # lab only: rime-migrate-recover runs a copy whose subvolume deletes (and relabel) are not committed before the
        # record says rolled back (the defect the 2026-12-15 run found)
        record(vm, "mutant-no-commit", r"""set -e; install -d /usr/local/bin
sed -e 's/"--commit-after", //' -e 's/run(\["btrfs", "filesystem", "sync", top\][^)]*)/None/' \
  /usr/libexec/rime-migrate > /usr/local/bin/rime-migrate-no-commit
test "$(grep -c -- '--commit-after' /usr/local/bin/rime-migrate-no-commit)" = 0
test "$(grep -c -- '--commit-after' /usr/libexec/rime-migrate)" -ge 3
test "$(grep -c -- '"filesystem", "sync"' /usr/local/bin/rime-migrate-no-commit)" = 0
test "$(grep -c -- '"filesystem", "sync"' /usr/libexec/rime-migrate)" -ge 3
python3 -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' /usr/local/bin/rime-migrate-no-commit
chmod 755 /usr/local/bin/rime-migrate-no-commit; restorecon -v /usr/local/bin/rime-migrate-no-commit
install -d /etc/systemd/system/rime-migrate-recover.service.d
printf '[Service]\nExecStart=\nExecStart=/usr/local/bin/rime-migrate-no-commit recover\n' \
  > /etc/systemd/system/rime-migrate-recover.service.d/mutant.conf
systemctl daemon-reload; systemctl show -P ExecStart rime-migrate-recover.service""", ok=True)
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out or "fallback armed" not in out:
        raise Timeout(f"[bootc1] rime update did not install the move with the fallback armed (exit {rc})")
    rc2, rec = bootc_records(vm, "after-move")
    if '"fallback": "armed"' not in rec or "rime-migrate-fallback ###" not in rec:
        raise Timeout("[bootc1] the record or custom.cfg does not show the fallback armed")
    env = esp_env(vm, "armed-boot-env")
    if env.get("rime_move") != "armed" or env.get("rime_boot_ok") != "0":
        raise Timeout(f"[bootc1] boot.env is not armed: {env}")
    # the passphrase disk: ttyS0 last, so systemd's status lines and the emergency shell's text reach the serial port
    # (with tty0 last they go to the screen only); plymouth.ignore-serial-consoles keeps Plymouth's splash and prompt
    lab_console(vm, tty0_last=False)
    sabotage(vm, a.mutant == "no-apply")
    D.poweroff(vm)
    # NixOS, first start: (the passphrase typed at Plymouth's prompt, so the start fails for the sabotage and not for
    # an unanswered prompt) it hangs in emergency mode; the owner holds the power button
    vm = VM(a, "nixos-try1", w)
    title = booting(vm, "nixos-try1")
    if "Rime" not in title or "ostree" in title:
        raise Timeout(f"[nixos-try1] the first start after the move is not NixOS: {title!r}")
    if passphrase(a):
        screen_unlock(a, vm)
    vm.expect(EMERGENCY, 900, fail=r"login: |Reached target.*Multi-User")
    vm.screendump(os.path.join(a.logs, f"{a.kind}-nixos-try1-emergency.png"))
    say("[nixos-try1] NixOS stopped in emergency mode: cutting the power")
    cut(vm)
    # the old system picked from the menu between the two: it must not count against NixOS
    picked_old_is_given_back(a, w, "tried1")
    # second start: the power goes early in NixOS's start (A: at systemd's first status line in the initrd; the
    # passphrase disk prints none on the serial port, so 5 s after the passphrase)
    vm = VM(a, "nixos-try2", w)
    title = booting(vm, "nixos-try2")
    if "Rime" not in title or "ostree" in title:
        raise Timeout(f"[nixos-try2] the second start is not NixOS: {title!r}")
    if passphrase(a):
        screen_unlock(a, vm)
        # NixOS prints no status lines on the serial port with ttyS0 last either (only the emergency shell's text)
        time.sleep(5)
        say("[nixos-try2] the power is cut 5 s after the passphrase, while NixOS starts")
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
    # The cut comes the moment the unit stops: the lab drop-in writes its own line to ttyS0 on every disk (the L disk
    # prints no unit status there). The record says rolled back by then, so whatever the take-back deleted must
    # already be on disk (`--mutant no-commit` drops the commits and must fail below). The passphrase disk stops at
    # its LUKS prompt first: recover runs only once the volume is open.
    unlock(a, vm)
    m = vm.expect(r"RIME-RECOVER-STOPPED result=(\w+)", 600, fail=FAIL_BOOT)
    cut(vm)
    result = m.group(1).decode()
    say(f"[fallback] rime-migrate-recover stopped (result={result}): the power was cut at once")
    if result != "success":
        raise Timeout(f"[fallback] rime-migrate-recover did not succeed on the fallback start: {result}")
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


def scenario_blessing_fails(a):
    """NixOS starts well but cannot record it (rime-boot-good masked, lab only): the fallback must not take it back."""
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    rc, out = run_update(vm, "rime-update-moves")
    if rc != 0 or MOVED not in out or "fallback armed" not in out:
        raise Timeout(f"[bootc1] rime update did not install the move with the fallback armed (exit {rc})")
    lab_console(vm, extra=["systemd.mask=rime-boot-good.service"])
    D.poweroff(vm)
    for i in (1, 2):
        name = f"nixos-good{i}"
        vm = VM(a, name, w)
        nixos_up(a, vm, name)
        vm.login()
        if i == 1:
            # H3: a start counts as good only once a person logged in at the greeter (first-login.json)
            rc, lu = record(vm, f"{name}-last-user", "echo last-user=$(cat /var/lib/rime-greet/last-user 2>/dev/null)",
                            ok=False)
            vm.send("exit\n")
            greeter_login(a, vm, "last-user=alex" in lu)
        nixos_root(vm)
        rc, out = record(vm, f"{name}-state", "for i in $(seq 120); do systemctl is-active -q greetd && break; sleep 1;"
                         " done; ls /var/lib/rime/nixos-bridge/first-login.json;"
                         " echo greetd=$(systemctl is-active greetd); echo good=$(systemctl show -P LoadState"
                         " rime-boot-good.service); for i in $(seq 60); do [ \"$(systemctl show -P ActiveState"
                         " rime-migrate-good-boot.service)\" = activating ] || break; sleep 1; done; cat"
                         " /var/lib/rime/nixos-bridge/good-boots.json; echo; " + ESP_ENV, timeout=300, ok=False)
        env = dict(re.findall(r"^ENV (\w+)=(\S*)", out, re.M))
        if "greetd=active" not in out or "good=masked" not in out or out.count('"boot_id"') != i:
            raise Timeout(f"[{name}] not a NixOS that started well with mark-good masked")
        if env.get("rime_boot_ok") == "1" or env.get("rime_move") != ("tried1" if i == 1 else "tried2"):
            raise Timeout(f"[{name}] the boot loader's count is not what a start that cannot bless leaves: {env}")
        D.poweroff(vm)
    vm = VM(a, "fallback", w)
    title = booting(vm, "fallback")
    if "ostree" not in title:
        raise Timeout(f"[fallback] the third start is not the old system: {title!r}")
    bootc_up(a, vm)
    props, out = recover_unit(vm, "recover")
    if props.get("ActiveState") != "inactive" or props.get("Result") != "success":
        raise Timeout(f"[fallback] rime-migrate-recover.service did not finish cleanly: {props}")
    if "Nothing is taken back" not in out:
        raise Timeout("[fallback] recover did not see NixOS's good start")
    env = esp_env(vm, "fallback-boot-env")
    if env.get("rime_move") != "blessed":
        raise Timeout(f"[fallback] the count is not blessed after recover: {env}")
    rc2, rec = bootc_records(vm, "after-recover")
    if '"rolled back"' in rec or '"done": null' in rec or not re.search(r"path @nixos$", rec, re.M):
        raise Timeout("[fallback] the move was taken back from a NixOS that had started well")
    D.poweroff(vm)
    vm = VM(a, "nixos-again", w)
    title = booting(vm, "nixos-again")
    if "Rime" not in title or "ostree" in title:
        raise Timeout(f"[nixos-again] the start after recover is not NixOS: {title!r}")
    if passphrase(a):
        screen_unlock(a, vm)
    # the getty's banner; vm.login() then waits for its login prompt
    vm.expect(r"Welcome to (NixOS|Rime OS)", 900, fail=FAIL_BOOT)
    vm.login()
    nixos_root(vm)
    record(vm, "nixos-again-state", "systemctl is-active greetd; readlink /run/current-system", ok=False)
    D.poweroff(vm)


GATE = "/usr/share/rime-os/nixos-move.json"


def scenario_machines(a):
    """The per-machine gate (\"machines\": [...]) in a guest, one form at a time, bind-mounted over the lab gate."""
    w = fresh_work(a, a.scenario)
    vm = first_vm(a, w)
    bootc_up(a, vm, prep=True)
    if a.tpm:
        vm = tpm_bind(a, vm)
    network(vm)
    rc, out = record(vm, "machine-id", "/usr/libexec/rime-nixos-move machine-id; systemd-id128 machine-id"
                     " --app-specific=18021e28aa674a6c856dd735a667274a; python3 -c 'import json; g = json.load(open("
                     f"\"{GATE}\")); print(\"REF\", g[\"payload\"]); print(\"UNTIL\", g[\"bootc_until\"])'", ok=True)
    # not anchored at the start: the shell's OSC 3008 prompt sequence sits in front of the first line
    ids = re.findall(r"(?<![0-9a-f])([0-9a-f]{32})\s*$", out, re.M)   # not the tail of the REF line's digest
    if len(ids) != 2 or ids[0] != ids[1]:
        raise Timeout(f"[machines] rime-nixos-move machine-id is not systemd-id128's app-specific id: {ids}")
    own = ids[0]
    other = own[:-1] + ("0" if own[-1] != "0" else "1")
    ref = re.search(r"^REF (\S+)", out, re.M).group(1)
    until = re.search(r"^UNTIL (\S+)", out, re.M).group(1)
    # every call of the bridge, logged: a shim bound over /usr/libexec/rime-migrate for this boot only
    record(vm, "bridge-shim", "set -e; cp -a /usr/libexec/rime-migrate /run/rime-migrate.real; printf '#!/bin/sh\\n"
           "echo \"$(date +%%s) $*\" >> /run/bridge-calls\\nexec /run/rime-migrate.real \"$@\"\\n' > /run/rime-migrate.shim;"
           " chmod 755 /run/rime-migrate.shim; chcon --reference=/usr/libexec/rime-migrate /run/rime-migrate.shim"
           " /run/rime-migrate.real; : > /run/bridge-calls; mount --bind /run/rime-migrate.shim /usr/libexec/rime-migrate;"
           " cat /usr/libexec/rime-migrate", ok=True)
    forms = (("malformed", '"machines": "%s"' % own, "is not a non-empty list of machine ids"),
             ("unlisted", '"machines": ["%s"]' % other, '"state": "off", "text": "the automatic move to Rime OS on NixOS is '
              'not on for this computer'),
             ("listed", '"machines": ["%s", "%s"]' % (other, own), '"state": "moves"'))
    for tag, machines, says in forms:
        gate = '{"automatic": true, "payload": "%s", "bootc_until": "%s", "serial": 1, %s}' % (ref, until, machines)
        record(vm, f"{tag}-gate", f"set -e; printf '%s\\n' '{gate}' > /run/gate-{tag}.json; if findmnt -rn {GATE}"
               f" >/dev/null; then umount {GATE}; fi; chcon --reference={GATE} /run/gate-{tag}.json; mount --bind"
               f" /run/gate-{tag}.json {GATE}; cat {GATE}", ok=True)
        # status exits 10 when the move is off for this computer, so it is read on its own, not under set -e
        rc, st = record(vm, f"{tag}-status", "/usr/libexec/rime-nixos-move status; /usr/libexec/rime-nixos-move status"
                        " --json", ok=False)
        if says not in st:
            raise Timeout(f"[machines-{tag}] rime-nixos-move status does not say {says!r}")
        reg0 = len(registry_requests(a))
        ns = notice_state(vm, f"{tag}-notice")
        rc, out = run_update(vm, f"{tag}-update", timeout=5400)
        rc2, calls = record(vm, f"{tag}-bridge-calls", "cat /run/bridge-calls; echo CALLS=$(wc -l < /run/bridge-calls)",
                            ok=False)
        n_calls = int(re.search(r"CALLS=(\d+)", calls).group(1))
        reg = registry_requests(a)[reg0:]
        rc3, rec = bootc_records(vm, f"{tag}-records")
        say(f"[machines-{tag}] notice {ns}; bridge calls {n_calls}; registry requests {len(reg)}")
        if tag != "listed":
            if ns or MOVED in out or n_calls or reg or not re.search(r"NO-RECORD$", rec, re.M) \
                    or not re.search(r"NO-ATTEMPT$", rec, re.M):
                raise Timeout(f"[machines-{tag}] a machine the gate does not name was asked about the move: notice {ns}, "
                              f"bridge calls {n_calls}, registry requests {len(reg)}")
            continue
        if ns.get("move_state") != "moves" or rc != 0 or MOVED not in out or not n_calls or not reg:
            raise Timeout(f"[machines-listed] the machine the list names did not move: exit {rc}, notice {ns}, bridge "
                          f"calls {n_calls}, registry requests {len(reg)}")
        if '"done"' not in rec or '"installed"' not in rec:
            raise Timeout("[machines-listed] the start record is not done or the attempt not installed")
    lab_console(vm)
    D.poweroff(vm)
    vm = VM(a, "nixos1", w)
    nixos_up(a, vm, "nixos1")
    vm.login()
    nixos_checks(a, vm, "nixos1-checks")
    nixos_root(vm)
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


def registry(a):
    """lab-registry.py in the background for the whole run, when sunset.sh step payload made a layout. With --trust it
    serves the bootc image only (the disks' origin) and an empty payload layout: the payload comes from GHCR."""
    layout = os.path.join(a.lab, "registry")
    if a.trust:
        layout = os.path.join(a.lab, "no-payload")
        os.makedirs(os.path.join(layout, "blobs", "sha256"), exist_ok=True)
    elif not os.path.exists(os.path.join(layout, "index.json")):
        return
    keys = os.path.join(a.lab, "keys")
    # the bootc image as well, by the tag the lab disks' origin names (sunset.sh TARGET): rime-nixos-move asks
    # `bootc upgrade --check` before it moves anything, and an origin that cannot answer defers the move
    image = ["--image", f"rime-os:lab={os.path.join(a.lab, 'oci')}"] if os.path.exists(
        os.path.join(a.lab, "oci", "index.json")) else []
    p = subprocess.Popen([sys.executable, "-u", os.path.join(os.path.dirname(__file__), "lab-registry.py"), "serve",
                          layout, "--cert", os.path.join(keys, "registry.pem"), "--key", os.path.join(keys, "registry.key"),
                          "--log", os.path.join(a.logs, "registry.log")] + image,
                         stdout=open(os.path.join(a.logs, "registry.out"), "w"), stderr=subprocess.STDOUT)
    atexit.register(p.terminate)
    import socket
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", 5000), 0.2).close()
            say("lab registry up on 127.0.0.1:5000 (the guest's 10.0.2.2:5000)")
            return
        except OSError:
            time.sleep(0.1)
    raise Timeout("the lab registry did not start")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["move", "after-move", "refused", "cut-early", "cut-mid", "cut-late",
                                         "cut-synced", "cut-committed", "sb-off", "sb-off-after", "first-boot-fails",
                                         "blessing-fails", "machines", "wrong-signer", "console-probe", "back-nixos",
                                         "no-login", "no-greeter", "big-home", "separate-fs"])
    ap.add_argument("--mutant", choices=["no-apply", "no-commit"], default=None)
    ap.add_argument("--trust", action="store_true",
                    help="the disk is an image CI built from this branch, with a gate-only layer naming a published "
                         "payload (sunset.sh TRUST_PAYLOAD): the new system's H2/H3 units are not asserted")
    ap.add_argument("--trace-recover", action="store_true")
    ap.add_argument("--kind", choices=["A", "L"], default="A")
    ap.add_argument("--tpm", action="store_true")
    ap.add_argument("--lab", default="/lab")
    ap.add_argument("--logs", default="/art")
    ap.add_argument("--code", default="/ovmf/code-secboot.raw")
    a = ap.parse_args()
    if a.trust:
        global NETWORK_URL
        NETWORK_URL = TRUST_NETWORK_URL
    if a.tpm and a.kind != "L":
        ap.error("--tpm needs --kind=L")
    if a.scenario == "console-probe" and (a.kind != "L" or a.tpm):
        ap.error("console-probe needs --kind=L without --tpm (the passphrase disk)")
    if a.mutant and a.scenario != "first-boot-fails":
        ap.error("--mutant is first-boot-fails")
    if a.scenario == "separate-fs" and a.kind != "A":
        ap.error("separate-fs runs on disk A (the refusal reads mounts, not the disk's layout)")
    a.suffix = ("-L" if a.kind == "L" else "") + ("-tpm" if a.tpm else "")
    # resumes a disk whose slot is bound (with Secure Boot off, a slot that no longer opens)
    a.tpm_bound = a.tpm and a.scenario == "after-move"
    a.vm_extra = lambda vm: swtpm(a, vm)
    a.payload, a.no_backup, a.nic = None, True, "user,model=virtio-net-pci"
    a.mem = 4096   # the build host runs other VMs and builds: 4 GB and 4 vCPUs per guest, one guest at a time
    a.sb = a.scenario not in ("sb-off", "sb-off-after")
    # Secure Boot off: no keys at all (setup mode). With --tpm, rime-luks-enroll binds no slot while Secure Boot is
    # off or in setup mode (declined reason=secure-boot-off; measured 2026-12-16), so a TPM-bound machine with Secure
    # Boot off is one whose owner turned it off after the binding: the slot is bound under Secure Boot, then the
    # firmware's SecureBootEnable goes off with the keys kept (tpm_bind), and PCR 7 no longer matches the slot
    a.vars = (os.path.join(a.lab, "fw", "vars-sb-sunset.fd") if a.sb or a.tpm else "/ovmf/vars-sb-off.fd")
    a.work = None
    os.makedirs(a.logs, exist_ok=True)
    say(f"sunset {a.scenario}: Secure Boot {'ON (Rime MOK only)' if a.sb else 'OFF'}, network on, disk {a.kind}"
        + (" (LUKS2" + (", TPM2-bound)" if a.tpm else ", passphrase)") if a.kind == "L" else ""))
    registry(a)
    {"move": scenario_move, "console-probe": scenario_move, "blessing-fails": scenario_blessing_fails,
     "machines": scenario_machines, "after-move": scenario_after_move, "sb-off": scenario_move,
     "sb-off-after": scenario_after_move, "refused": scenario_refused,
     "cut-early": lambda a: scenario_cut(a, "early"), "cut-mid": lambda a: scenario_cut(a, "mid"),
     "cut-late": lambda a: scenario_cut(a, "late"), "cut-synced": lambda a: scenario_cut(a, "synced"),
     "cut-committed": lambda a: scenario_cut(a, "committed"), "back-nixos": scenario_move,
     "no-login": scenario_no_login, "no-greeter": scenario_no_login, "big-home": scenario_no_login,
     "separate-fs": scenario_separate_fs,
     "first-boot-fails": scenario_first_boot_fails, "wrong-signer": scenario_wrong_signer}[a.scenario](a)
    say(f"SUNSET {a.scenario}: PASS")


if __name__ == "__main__":
    try:
        main()
    except Timeout as e:
        say(f"FAIL: {e}")
        sys.exit(1)
