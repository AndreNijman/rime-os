#!/usr/bin/env python3
"""mirror-drive.py ROW: mirror.sh's two rows, one KVM guest at a time, with sunset-drive.py's helpers.

  key-absent  disk A: Secure Boot on, MokList = [the lab's third-party key] only, the image's kernel signed by that key,
              the measured machine's extra kernel arguments, the lab registry as the origin, and the per-machine gate
              naming this guest. `rime update` must refuse `secureboot-key-not-enrolled` (and tell the user the two
              ways out), `rime-migrate check --json` must name it, nothing the move would write may have changed (the
              landmarks below), and the next start is the same bootc system.
  mirror      disk M: the same, plus a LOCAL origin (containers-storage) with the registry deployment as its rollback,
              a pinned deployment, nofail ext4 partitions under the home directory and at /var/lab, a CI runner
              unit, two system extensions and a TPM2. `rime update` must refuse `origin-not-published`;
              `rime-migrate check --json` must name `separate-filesystem` and `secureboot-key-not-enrolled`; the
              landmarks are unchanged, and the next start is the same system with its mounts, runner and extensions.

The landmarks, read before and after the update in the same boot: every btrfs subvolume of the root, every file under
/boot (with its sha256), every file on the ESP (with its sha256), the NVRAM boot entries, the ostree deployments
(pinned included), /etc/fstab, and the bridge's state directory. Equal, byte for byte, or the row fails. The one file
the refused move writes is its attempt record (/var/lib/rime/nixos-move/attempt.json, result "refused").
"""
import argparse
import difflib
import importlib.machinery
import importlib.util
import os
import re
import sys

_l = importlib.machinery.SourceFileLoader("sunset_drive", os.path.join(os.path.dirname(__file__), "sunset-drive.py"))
_s = importlib.util.spec_from_loader("sunset_drive", _l)
S = importlib.util.module_from_spec(_s)
_l.exec_module(S)
D, VM, Timeout, say, record = S.D, S.VM, S.Timeout, S.say, S.record

KARGS = ("lockdown=integrity", "module.sig_enforce=1", "intel_iommu=on", "iommu.passthrough=0",
         "sysctl.kernel.kexec_load_disabled=1")
TP_CN = "Lab third-party kernel key"
RIME_CN = "APEX-OS Secure Boot key"   # the Rime MOK certificate's subject (nix/pkgs/kernel/signing/rime-mok.pem)
# Markers computed by the guest's shell, so the echoed command (which a terminal may wrap anywhere) never matches.
LANDMARKS = "; ".join([
    "echo LM-$((40+2))-BEGIN",
    "r=$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//'); mkdir -p /run/lm; mount -o ro,subvolid=5 \"$r\" /run/lm",
    "btrfs subvolume list /run/lm | sort; echo SUBVOL-LIST-RC=${PIPESTATUS[0]}",
    # /boot: a directory of the top level on disk A and M, its own ext4 partition on disk L (and T)
    "b=/run/lm/boot; [ \"$(findmnt -no FSTYPE /boot)\" = ext4 ] && b=/boot",
    "(cd \"$b\" && find . -type f | sort | xargs sha256sum)",
    "umount /run/lm",
    "e=$(lsblk -lnpo NAME,PARTTYPE | awk 'tolower($2)==\"c12a7328-f81f-11d2-ba4b-00a0c93ec93b\"{print $1; exit}')",
    "mkdir -p /run/lm-esp; mount -o ro \"$e\" /run/lm-esp",
    "(cd /run/lm-esp && find . -type f | sort | xargs sha256sum)",
    "umount /run/lm-esp",
    "efibootmgr -v",
    "ostree admin status",
    "sha256sum /etc/fstab",
    "ls -la /var/lib/rime/nixos-bridge 2>&1",
    "echo LM-$((40+2))-END",
])


def landmarks(vm, name):
    rc, out = record(vm, name, LANDMARKS, timeout=300, ok=False)
    # the guest's shell puts an OSC 3008 sequence before the first line of output: BEGIN is not at a line start (the
    # echoed command line holds LM-$((40+2)), never the computed marker)
    m = re.search(r"LM-42-BEGIN[ \t]*$(.*?)^LM-42-END\s*$", out, re.M | re.S)
    if not m:
        raise Timeout(f"[{vm.name}] the landmarks were not read ({name})")
    body = m.group(1).strip()
    # The lab disks' root is the btrfs top level itself, which holds no subvolume of its own: sentinel() makes one,
    # so a listing that failed, or a parse that read nothing, cannot pass as "no subvolume, before and after".
    if not re.search(r"^SUBVOL-LIST-RC=0$", body, re.M) or not re.search(r"^ID \d+ .* path lab-landmark$", body, re.M):
        raise Timeout(f"[{vm.name}] the landmarks list no subvolume, or the listing failed ({name})")
    for want in ("vmlinuz", "EFI/fedora/shimx64.efi", "ostree"):
        if want not in body:
            raise Timeout(f"[{vm.name}] the landmarks lack {want!r} ({name}): nothing to compare")
    return body


def same_landmarks(a, vm, before, after):
    if before == after:
        say(f"[{vm.name}] landmarks unchanged: {len(before.splitlines())} lines (subvolumes, /boot, ESP, NVRAM, "
            "deployments, fstab, bridge state)")
        return
    diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", lineterm=""))
    with open(os.path.join(a.logs, "landmarks.diff"), "w") as f:
        f.write(diff + "\n")
    raise Timeout(f"[{vm.name}] the refused update changed the machine:\n{diff[:2000]}")


def measured(a, vm):
    """Secure Boot on, the tp key the only MOK, no Rime key, the kernel arguments and lockdown as measured."""
    rc, out = record(vm, "measured", "cat /proc/cmdline; cat /sys/kernel/security/lockdown; mokutil --sb-state;"
                     " mokutil --list-enrolled | grep -E 'Subject:'; mokutil --db | grep -E 'Subject:';"
                     # the image's bootloader-update.service holds the sysroot lock for a while after a start: retry
                     " for i in $(seq 120); do o=$(timeout 5 bootc status --format=json 2>/dev/null) && break; sleep 5;"
                     " done; printf '%s' \"$o\" | python3 -c 'import json,sys; b=json.load(sys.stdin)[\"status\"];"
                     " print(\"ORIGIN\", json.dumps(b[\"booted\"][\"image\"][\"image\"]),"
                     " \"ROLLBACK\", json.dumps((b.get(\"rollback\") or {}).get(\"image\", {}).get(\"image\")))'",
                     timeout=900, ok=False)
    for k in KARGS:
        if not re.search(r"(^|\s)" + re.escape(k) + r"(\s|$)", out, re.M):
            raise Timeout(f"[{vm.name}] the kernel command line lacks {k}")
    if not re.search(r"^none \[integrity\] confidentiality\s*$", out, re.M):
        raise Timeout(f"[{vm.name}] lockdown is not integrity")
    if not re.search(r"^SecureBoot enabled\s*$", out, re.M):
        raise Timeout(f"[{vm.name}] Secure Boot is not enabled")
    if TP_CN not in out or RIME_CN in out:
        raise Timeout(f"[{vm.name}] MokList/db is not [the lab's third-party key] without the Rime key")
    return out


def listed_gate(vm):
    """The per-machine gate naming this guest, bind-mounted over the lab layer's (as the owner would publish it)."""
    rc, out = record(vm, "machine-id", "/usr/libexec/rime-nixos-move machine-id; python3 -c 'import json; g = json.load("
                     f"open(\"{S.GATE}\")); print(\"REF\", g[\"payload\"])'", ok=True)
    own = re.findall(r"(?<![0-9a-f])([0-9a-f]{32})\s*$", out, re.M)
    ref = re.search(r"^REF (\S+)", out, re.M)
    if len(own) != 1 or not ref:
        raise Timeout(f"[{vm.name}] could not read this guest's machine id and the payload: {own}")
    gate = '{"automatic": true, "payload": "%s", "serial": 1, "machines": ["%s"]}' % (ref.group(1), own[0])
    record(vm, "listed-gate", f"set -e; printf '%s\\n' '{gate}' > /run/gate-listed.json; chcon --reference={S.GATE}"
           f" /run/gate-listed.json; mount --bind /run/gate-listed.json {S.GATE}; cat {S.GATE};"
           " /usr/libexec/rime-nixos-move status", ok=True)


def refusals(vm, name):
    rc, out = record(vm, name, "/usr/libexec/rime-migrate check --json > /run/check.json; echo CHECK-EXIT=$?;"
                     " python3 -c 'import json; r = json.load(open(\"/run/check.json\"))[\"refusals\"];"
                     " print(\"REFUSALS\", \" \".join(x[\"name\"] for x in r)); [print(\"-\", x[\"name\"], x[\"text\"])"
                     " for x in r]'", timeout=600, ok=False)
    m = re.search(r"^REFUSALS ([a-z0-9 -]*)$", out, re.M)
    if not m:
        raise Timeout(f"[{vm.name}] rime-migrate check --json gave no refusal list")
    got = m.group(1).split()
    say(f"[{vm.name}] rime-migrate check refuses: {', '.join(got) or 'nothing'}")
    return got, out


def sentinel(vm):
    """A subvolume of the lab's own in the top level (made once; the disk keeps it between starts), so the landmarks'
    subvolume list is never empty."""
    record(vm, "landmark-subvolume", "set -e; r=$(findmnt -no SOURCE /sysroot | sed 's/\\[.*//'); mkdir -p /run/lms;"
           " mount -o subvolid=5 \"$r\" /run/lms; [ -d /run/lms/lab-landmark ] || btrfs subvolume create"
           " /run/lms/lab-landmark; umount /run/lms", ok=True)


def refused_untouched(a, vm, want_update, want_check):
    sentinel(vm)
    before = landmarks(vm, "landmarks-before")
    rc, out = S.run_update(vm, "rime-update", timeout=3600)
    if S.MOVED in out or f"REFUSED [{want_update}]" not in out:
        raise Timeout(f"[{vm.name}] rime update did not refuse {want_update} (exit {rc})")
    if want_update == "secureboot-key-not-enrolled" and (
            "mokutil --import /usr/share/rime-os/secureboot/rime-mok.der" not in out or "turn Secure Boot off" not in out):
        raise Timeout(f"[{vm.name}] the refusal does not tell the user the two ways out")
    got, ctext = refusals(vm, "check")
    if "secureboot-key-not-enrolled" in want_check and not re.search(
            r"^- secureboot-key-not-enrolled .*were read, and the key is in neither .*\(rime_key: absent\)", ctext, re.M):
        raise Timeout(f"[{vm.name}] the key refusal does not say the lists were read and the key is absent")
    missing = [n for n in want_check if n not in got]
    if missing:
        raise Timeout(f"[{vm.name}] rime-migrate check did not name {missing} (it named {got})")
    after = landmarks(vm, "landmarks-after")
    same_landmarks(a, vm, before, after)
    rc, rec = S.bootc_records(vm, "records")
    if not re.search(r"NO-RECORD$", rec, re.M) or '"refused"' not in rec:
        raise Timeout(f"[{vm.name}] a start record exists, or the attempt is not recorded as refused")
    return got


def again(a, w, check_state=None):
    vm = VM(a, "bootc2", w)
    S.bootc_up(a, vm)
    measured(a, vm)
    if check_state:
        check_state(vm, "bootc2-state")
    D.poweroff(vm)


def row_key_absent(a):
    w = S.fresh_work(a, "key-absent")
    vm = S.first_vm(a, w)
    S.bootc_up(a, vm, prep=True)
    if a.tpm:
        # T: the installer's binding of the LUKS root to the TPM (PCR 7), then a start that must not ask
        vm = S.tpm_bind(a, vm)
    out = measured(a, vm)
    if '"transport": "registry"' not in out:
        raise Timeout("[key-absent] the origin is not the lab registry")
    S.network(vm)
    listed_gate(vm)
    got = refused_untouched(a, vm, "secureboot-key-not-enrolled", ["secureboot-key-not-enrolled"])
    if got != ["secureboot-key-not-enrolled"]:
        raise Timeout(f"[key-absent] check refused more than the key: {got}")
    D.poweroff(vm)
    again(a, w)


MIRROR_STATE = ("for m in /var/home/alex/Games /var/home/alex/Projects/work /var/lab; do findmnt -rno"
                " TARGET,SOURCE,FSTYPE,OPTIONS \"$m\"; done;"
                " systemctl is-active lab-ci-runner.service; systemd-sysext status; cat /usr/share/lab-anticheat/marker"
                " /usr/share/lab-user/marker; ls /dev/tpmrm0; ostree admin status")


def row_mirror(a):
    w = S.fresh_work(a, "mirror")
    vm = S.first_vm(a, w)
    S.bootc_up(a, vm, prep=True)
    out = measured(a, vm)
    if '"transport": "containers-storage"' not in out or "localhost/rime-local:latest" not in out \
            or '"transport": "registry"' not in out:
        raise Timeout("[mirror] not a local origin with a registry rollback")
    mirror_state(vm, "state")
    S.network(vm)
    listed_gate(vm)
    refused_untouched(a, vm, "origin-not-published", ["separate-filesystem", "secureboot-key-not-enrolled"])
    D.poweroff(vm)
    again(a, w, mirror_state)


def mirror_state(vm, name):
    """The measured machine's mounts, runner, extensions, TPM and pinned deployment, from output lines."""
    rc, st = record(vm, name, MIRROR_STATE, ok=True)
    # matched against output lines: the echoed command holds every path and marker name too
    for want in (r"/var/home/alex/Games /dev/vd\w+ ext4 ", r"^/var/home/alex/Projects/work /dev/vd\w+ ext4 ",
                 r"^/var/lab /dev/vd\w+ ext4 ", r"^lab-anticheat\s*$", r"^lab-user\s*$", r"^/dev/tpmrm0\s*$",
                 r"^\s+Pinned: yes\s*$"):
        if not re.search(want, st, re.M):
            raise Timeout(f"[{vm.name}] the machine is not as measured: no {want!r}")
    if not re.search(r"^active\s*$", st, re.M):
        raise Timeout(f"[{vm.name}] the CI runner unit is not active")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("row", choices=["key-absent", "mirror"])
    ap.add_argument("--kind", choices=["A", "L", "T"], default="A",
                    help="key-absent only: disk A, disk L with the passphrase typed, or disk L bound to a TPM (T)")
    ap.add_argument("--lab", default="/lab")
    ap.add_argument("--logs", default="/art")
    ap.add_argument("--code", default="/ovmf/code-secboot.raw")
    a = ap.parse_args()
    a.scenario, a.mutant, a.trust, a.trace_recover = a.row, None, False, False
    if a.row == "mirror" and a.kind != "A":
        ap.error("--kind is for key-absent")
    a.tpm = a.row == "mirror" or a.kind == "T"
    a.suffix = "" if a.kind == "A" else f"-{a.kind}"
    a.kind = "M" if a.row == "mirror" else "L" if a.kind == "T" else a.kind
    a.tpm_bound = False
    a.payload, a.no_backup, a.nic = None, True, "user,model=virtio-net-pci"
    a.mem = 4096
    a.sb = True
    a.vars = os.path.join(a.lab, "fw", "vars-mirror.fd")
    a.work = None
    data = os.path.join(a.lab, "disks", "M", "data.raw")

    def extra(vm):
        args = S.swtpm(a, vm)
        if a.row == "mirror":
            # the data disk, read-write but through a per-run overlay so the row starts from the same disk every time
            ov = os.path.join(vm.w, "data.qcow2")
            if not os.path.exists(ov):
                S.subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw", "-b", data, ov], check=True)
            args += ["-drive", f"file={ov},format=qcow2,if=none,id=data0",
                     "-device", "virtio-blk-pci,drive=data0,serial=labdata"]
        return args
    a.vm_extra = extra
    os.makedirs(a.logs, exist_ok=True)
    say(f"mirror {a.row}{a.suffix}: Secure Boot ON (MokList = [{TP_CN}] only), disk {a.kind},"
        f" TPM {'on' if a.tpm else 'off'}")
    S.registry(a)
    {"key-absent": row_key_absent, "mirror": row_mirror}[a.row](a)
    say(f"MIRROR {a.row}{a.suffix}: PASS")


if __name__ == "__main__":
    try:
        main()
    except Timeout as e:
        say(f"FAIL: {e}")
        sys.exit(1)
