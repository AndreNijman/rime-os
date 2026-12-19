#!/usr/bin/env python3
"""rime-anticheat: what Easy Anti-Cheat Linux v2 asks of the running system, one line per requirement, and the
one-shot start of the anti-cheat game kernel (docs/nixos/anticheat.md).

  rime-anticheat check [--json]   read-only. Exit 0 when every requirement passes, 1 when one fails or cannot be
                                  read (the event log needs root: run it with sudo for a full answer).
  rime-anticheat boot-once        root. The next start boots the game kernel entry once; the one after it the
                                  default entry (rime-boot oneshot: EFI/rime/boot.env, cleared by GRUB first).
  rime-anticheat cancel           root. Withdraws a pending boot-once.
  rime-anticheat status [--json]  read-only. Whether the game entry can start on this machine, what is missing, and
                                  how old the pinned game kernel is.

The requirements are Epic's published list for EAC Linux v2. Two of them name keys ("signed with a well-known key",
"only well-known keys"); Epic publishes organisation names, not certificates. The checker passes a Machine Owner Key
only when its SHA-256 is one Rime has measured for such an organisation (WELL_KNOWN); a subject that merely names one
proves nothing, since anyone can put any subject in a certificate. That is the checker's reading, not Epic's
algorithm, and the checker never runs Easy Anti-Cheat: what EAC itself decides is not observed here.

$RIME_ANTICHEAT_ROOT, when set, is a prefix for every file read (the fixture tests run the shipped program against a
fake tree). It never names a program: modinfo and rime-boot-good are absolute store paths fixed at build time.
"""

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys

# Fixed at build time (nix/pkgs/rime-anticheat/default.nix substitutes them).
MODINFO = "@modinfo@"
ONESHOT = "@oneshot@"  # rime-boot-good --config <hook config>, or "" when rime.boot is off
HOOK = "@hook@"  # the boot hook (rewrites the menu), or "" when rime.boot is off
PIN = "@pin@"  # JSON: kernelRelease, date, vmlinuzSha256, signer, inTreeSigner, certSha256

ENTRY = "anticheat"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
DB_GUID = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"  # EFI_IMAGE_SECURITY_DATABASE_GUID (db)
X509_GUID = bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072")  # EFI_CERT_X509_GUID, on-disk byte order

# Certificates Rime has measured for organisations on Epic's well-known list, by the SHA-256 of the DER. Fedora's CA
# was read out of the MOK list shim hands on (OVMF lab, nix/probe/ovmf/anticheat-nixos); Universal Blue's is the pinned
# kernel certificate (pin.nix certSha256, added in well_known()). A MOK not listed here is not passed, whatever its
# subject says.
WELL_KNOWN = {
    "a3b384810d48f1666d5df01c0684c5f5325b57ef5dee5223d9bf66aeefef332e": "Fedora Secure Boot CA (Red Hat)",
}
# Organisation names on Epic's list. Used only to word a MOK Rime cannot confirm: one whose subject names such an
# organisation may be genuine (unknown), one that names none is not well-known (fail). Never to pass one.
WELL_KNOWN_NAMES = re.compile(r"canonical|fedora|red hat|universal blue|debian|suse|rocky|microsoft|alma", re.I)

# Printed before any command that enrols the vendor certificate (docs/nixos/anticheat.md, "Keys").
TRUST = (
    "Enrolling Universal Blue's kernel certificate as a Machine Owner Key makes everything Universal Blue signs with "
    "that key trusted under Secure Boot on this machine, not only this game kernel: any kernel image they have signed, "
    "including old ones with known vulnerabilities, will boot, and any module they have signed will load into Rime's "
    "own kernel in the default entry too. Rime cannot revoke it. Only you can remove it: sudo mokutil --delete with "
    "the certificate file it was enrolled from, confirmed in MokManager at the next start.")
# The certificate: in the running system's /etc, or, right after `rime anticheat enable` (its system waits for the
# next start: a new kernel), in the system the next start boots, the profile. The first that exists.
CERT_FILES = ("/etc/rime/anticheat/ub-kernel-signing.der",
              "/nix/var/nix/profiles/system/etc/rime/anticheat/ub-kernel-signing.der")


def cert_file():
    return next((c for c in CERT_FILES if os.path.exists(path(c))), CERT_FILES[0])


def import_command():
    return (f"sudo mokutil --import {cert_file()}, then confirm it in MokManager at the next start "
            "(docs/nixos/anticheat.md, \"Keys\")")
# `rime anticheat status` warns when the pinned game kernel is older than this: the entry gets no kernel security
# updates of its own, only when Rime moves the pin (docs/nixos/anticheat.md, "Updates").
STALE_DAYS = 45


def root():
    return os.environ.get("RIME_ANTICHEAT_ROOT", "")


def path(p):
    return root() + p


def read(p, mode="r"):
    with open(path(p), mode) as f:
        return f.read()


def pin():
    return json.loads(PIN)


class Result:
    def __init__(self, key, requirement, ok, detail):
        self.key, self.requirement, self.ok, self.detail = key, requirement, ok, detail

    def json(self):
        return {"key": self.key, "requirement": self.requirement,
                "result": {True: "pass", False: "fail", None: "unknown"}[self.ok], "detail": self.detail}


def efivar(name, guid):
    """The data of an EFI variable (efivarfs prefixes 4 bytes of attributes), or None."""
    try:
        return read(f"/sys/firmware/efi/efivars/{name}-{guid}", "rb")[4:]
    except OSError:
        return None


def cmdline():
    return read("/proc/cmdline").split()


# ── X.509 subjects out of an EFI signature list, without a crypto library ──

def der(data, i):
    """(tag, start of content, end of content) of the DER element at data[i]."""
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[i:i + k], "big")
        i += k
    return tag, i, i + n


def children(data, start, end):
    out, i = [], start
    while i < end:
        t, s, e = der(data, i)
        out.append((t, s, e))
        i = e
    return out


NAMES = {bytes.fromhex("550403"): "CN", bytes.fromhex("55040a"): "O", bytes.fromhex("55040b"): "OU"}


def subject(cert):
    """'O=..., OU=..., CN=...' of a DER certificate."""
    _, s, e = der(cert, 0)
    tbs = children(cert, *der(cert, s)[1:])
    if tbs and tbs[0][0] == 0xA0:  # [0] version
        tbs = tbs[1:]
    _, ss, se = tbs[4]  # serial, signature, issuer, validity, subject
    parts = []
    for _, rs, re_ in children(cert, ss, se):  # RDN sets
        for _, as_, ae in children(cert, rs, re_):  # AttributeTypeAndValue
            (ot, os_, oe), (vt, vs, ve) = children(cert, as_, ae)[:2]
            name = NAMES.get(bytes(cert[os_:oe]))
            if name:
                parts.append(f"{name}={bytes(cert[vs:ve]).decode('utf-8', 'replace')}")
    return ", ".join(parts)


def esl_certs(data):
    """The X.509 certificates of an EFI_SIGNATURE_LIST sequence."""
    out, i = [], 0
    while i + 28 <= len(data):
        stype = data[i:i + 16]
        list_size, header_size, sig_size = struct.unpack_from("<III", data, i + 16)
        if list_size < 28 or i + list_size > len(data):
            raise ValueError("damaged EFI signature list")
        j = i + 28 + header_size
        while sig_size > 16 and j + sig_size <= i + list_size:
            if stype == X509_GUID:
                out.append(bytes(data[j + 16:j + sig_size]))
            j += sig_size
        i += list_size
    return out


def mok_certs():
    """The Machine Owner Keys shim handed to the kernel (MokListRT), DER, or None when unreadable."""
    try:
        return esl_certs(read("/sys/firmware/efi/mok-variables/MokListRT", "rb"))
    except OSError:
        pass
    data = efivar("MokListRT", SHIM_GUID)
    return None if data is None else esl_certs(data)




def game_kernel_key_enrolled():
    """Whether shim can verify the game kernel: Universal Blue's certificate (the pinned one, by SHA-256) is in the
    MOK list or the firmware's db. None when neither list can be read."""
    want = pin()["certSha256"]
    lists = [mok_certs()]
    db = efivar("db", DB_GUID)
    lists.append(None if db is None else esl_certs(db))
    if all(l is None for l in lists):
        return None
    return any(hashlib.sha256(c).hexdigest() == want for l in lists if l for c in l)


def well_known(cert):
    """The organisation of a certificate Rime has measured (by SHA-256), or None."""
    digest = hashlib.sha256(cert).hexdigest()
    if digest == pin()["certSha256"]:
        return "Universal Blue"
    return WELL_KNOWN.get(digest)


# ── the TPM event log ──

def event_log(data):
    """[(pcr, type, event bytes, sha256 digest hex or None)] of a TCG2 crypto-agile event log (the kernel's
    binary_bios_measurements). The log is what the firmware and GRUB wrote; nothing here replays it against the TPM's
    PCRs or a quote."""
    # The first event is the SHA-1-format TCG_PCR_EVENT (pcr, type, sha1[20], size) carrying the Spec ID event.
    (size,) = struct.unpack_from("<I", data, 28)
    spec = data[32:32 + size]
    if not spec.startswith(b"Spec ID Event03"):
        raise ValueError("not a crypto-agile (TCG2) event log")
    (n,) = struct.unpack_from("<I", spec, 24)
    sizes = {}
    for k in range(n):
        alg, dsz = struct.unpack_from("<HH", spec, 28 + 4 * k)
        sizes[alg] = dsz
    out, i = [], 32 + size
    while i + 12 <= len(data):
        pcr, etype, count = struct.unpack_from("<III", data, i)
        i += 12
        sha256 = None
        for _ in range(count):
            (alg,) = struct.unpack_from("<H", data, i)
            if alg == 0x0B:
                sha256 = data[i + 2:i + 2 + sizes[alg]].hex()
            i += 2 + sizes[alg]
        (esz,) = struct.unpack_from("<I", data, i)
        i += 4
        out.append((pcr, etype, data[i:i + esz], sha256))
        i += esz
    return out


EV_IPL = 0x0D


def text(event):
    return bytes(event).rstrip(b"\0").decode("utf-8", "replace")


def read_log():
    """The parsed event log, or raises PermissionError (needs root) / OSError / ValueError."""
    return event_log(read("/sys/kernel/security/tpm0/binary_bios_measurements", "rb"))


def grub_loads(log):
    """What GRUB measured for this start: (kernel command line as measured, {path: sha256} of the files GRUB read
    into PCR 9, [initrd paths of the last `initrd` command]). GRUB measures `kernel_cmdline: <kernel path> <params>`
    into PCR 8 and each file it reads, with its digest, into PCR 9."""
    cmd = [text(e)[len("kernel_cmdline: "):] for p, t, e, _ in log
           if p == 8 and t == EV_IPL and bytes(e).startswith(b"kernel_cmdline: ")]
    files = {text(e): d for p, t, e, d in log if p == 9 and t == EV_IPL}
    initrd = [text(e)[len("grub_cmd: initrd "):].split() for p, t, e, _ in log
              if p == 8 and t == EV_IPL and bytes(e).startswith(b"grub_cmd: initrd ")]
    return (cmd[-1] if cmd else None), files, (initrd[-1] if initrd else [])


# ── the checks ──

def check_secure_boot():
    sb, setup = efivar("SecureBoot", EFI_GLOBAL), efivar("SetupMode", EFI_GLOBAL) or b"\0"
    if sb is None:
        return Result("secure-boot", "Secure Boot is on", False, "no SecureBoot variable (not booted through UEFI)")
    on = sb[:1] == b"\x01" and setup[:1] != b"\x01"
    return Result("secure-boot", "Secure Boot is on", on,
                  "enabled" if on else ("setup mode" if setup[:1] == b"\x01" else "disabled in the firmware"))


def check_tpm():
    try:
        major = read("/sys/class/tpm/tpm0/tpm_version_major").strip()
    except OSError:
        return Result("tpm", "TPM 2.0 is present", False, "no TPM (/sys/class/tpm/tpm0)")
    return Result("tpm", "TPM 2.0 is present", major == "2", f"TPM version {major}")


def check_kernel():
    p = pin()
    rel = read("/proc/sys/kernel/osrelease").strip()
    if rel != p["kernelRelease"]:
        return Result("kernel", "the kernel is signed with a well-known key", False,
                      f"running {rel}, not the anti-cheat game kernel {p['kernelRelease']}: start the "
                      "'game kernel, anti-cheat' entry (sudo rime anticheat boot-once)")
    # The file GRUB loaded, by the digest GRUB measured into PCR 9, when the event log can be read (root); without
    # it, the store copy this system was built from, and the detail says so: GRUB loaded a copy on the ESP.
    what = None
    try:
        cmd, files, _ = grub_loads(read_log())
        image = cmd.split()[0] if cmd else None
        if image in files and files[image]:
            digest, what = files[image], f"the image GRUB loaded ({image}, PCR 9 event)"
    except (OSError, ValueError, KeyError, struct.error):
        pass
    if what is None:
        try:
            with open(os.path.realpath(path("/run/booted-system/kernel")), "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
        except OSError as e:
            return Result("kernel", "the kernel is signed with a well-known key", None,
                          f"cannot read the booted kernel: {e}")
        what = ("the store copy this system was built from (/run/booted-system/kernel), not the ESP copy GRUB loaded: "
                "run with sudo to check that one through the event log")
    ok = digest == p["vmlinuzSha256"]
    return Result("kernel", "the kernel is signed with a well-known key", ok,
                  f"{rel}: {what} is Universal Blue's signed image (sha256 {digest[:16]}...)" if ok
                  else f"{rel}: {what} (sha256 {digest[:16]}...) is not Universal Blue's signed image")


def check_modules():
    p = pin()
    allowed = {p["inTreeSigner"], p["signer"]}
    try:
        names = [l.split()[0] for l in read("/proc/modules").splitlines() if l.strip()]
    except OSError as e:
        return Result("modules", "every loaded module is signed with a well-known key", None, str(e))
    rel = read("/proc/sys/kernel/osrelease").strip()
    # On a running system modinfo looks the module up under nixpkgs' kmod module directories
    # (/run/booted-system/kernel-modules/lib/modules/<uname -r>). Passing -k would make it read /lib/modules/<rel>,
    # which NixOS does not have, so -k goes only with a fixture root.
    base = ["-b", root(), "-k", rel] if root() else []
    signers, unsigned = {}, []
    for n in names:
        r = subprocess.run([MODINFO, *base, "-F", "signer", n], capture_output=True, text=True)
        s = r.stdout.strip()
        if r.returncode != 0 or not s:
            unsigned.append(n)
            continue
        signers.setdefault(s, []).append(n)
    bad = {s: m for s, m in signers.items() if s not in allowed}
    ok = bool(names) and not unsigned and not bad
    detail = "; ".join(f"{len(m)} by {s!r}" for s, m in sorted(signers.items()))
    if unsigned:
        detail += f"; unsigned or unreadable: {', '.join(sorted(unsigned))}"
    if bad:
        detail += f"; signers not expected here: {', '.join(sorted(bad))}"
    return Result("modules", "every loaded module is signed with a well-known key", ok,
                  detail or "no modules loaded")


def check_sig_enforce():
    try:
        v = read("/sys/module/module/parameters/sig_enforce").strip()
    except OSError as e:
        return Result("sig-enforce", "unsigned modules are refused (module.sig_enforce)", False, str(e))
    return Result("sig-enforce", "unsigned modules are refused (module.sig_enforce)", v == "Y",
                  "enforced" if v == "Y" else "not enforced")


def check_moks():
    req = "only well-known keys are enrolled (Machine Owner Keys)"
    certs = mok_certs()
    if certs is None:
        return Result("mok", req, None, "MokListRT cannot be read")
    parts, unconfirmed, foreign = [], 0, 0
    for c in certs:
        subj, org = subject(c), well_known(c)
        if org:
            parts.append(f"{subj} ({org}, sha256 {hashlib.sha256(c).hexdigest()[:16]}...)")
        elif WELL_KNOWN_NAMES.search(subj):
            unconfirmed += 1
            parts.append(f"{subj} (names a well-known organisation, but sha256 "
                         f"{hashlib.sha256(c).hexdigest()[:16]}... is not a certificate Rime has measured: unconfirmed)")
        else:
            foreign += 1
            parts.append(f"{subj} (NOT well-known)")
    detail = "; ".join(parts) or "none enrolled"
    if unconfirmed or foreign:
        detail += (". Every enrolled MOK is trusted for modules, so Epic requires all of them to be well-known: see "
                   "docs/nixos/anticheat.md 'Keys'")
    return Result("mok", req, False if foreign else (None if unconfirmed else True), detail)


def check_measured_boot():
    req = "the boot loader measured the kernel, its initrd and this start's command line"
    try:
        cmd, files, initrd = grub_loads(read_log())
    except PermissionError:
        return Result("measured-boot", req, None, "the TPM event log needs root: run `sudo rime anticheat check`")
    except (OSError, ValueError, KeyError, struct.error) as e:
        return Result("measured-boot", req, False, f"no readable TPM event log: {e}")
    if cmd is None:
        return Result("measured-boot", req, False, "no kernel command line in PCR 8")
    # GRUB's `linux` passes the kernel `BOOT_IMAGE=<path> <params>` and measures `<path> <params>`.
    running = read("/proc/cmdline").strip()
    if running.startswith("BOOT_IMAGE="):
        running = running[len("BOOT_IMAGE="):]
    problems = []
    if cmd.split() != running.split():
        problems.append(f"the measured command line is not this start's (/proc/cmdline): measured {cmd[:100]!r}")
    image = cmd.split()[0]
    if image not in files:
        problems.append(f"no PCR 9 event for the kernel image {image}")
    if not initrd:
        problems.append("no initrd command in PCR 8")
    missing = [i for i in initrd if i not in files]
    if missing:
        problems.append(f"no PCR 9 event for the initrd {', '.join(missing)}")
    if problems:
        return Result("measured-boot", req, False, "; ".join(problems))
    return Result("measured-boot", req, True,
                  f"PCR 8 holds this start's command line; PCR 9 the kernel {image} and {len(initrd)} initrd file(s) "
                  "(the log as written, not replayed against the TPM)")


def check_iommu():
    args = cmdline()
    try:
        units = os.listdir(path("/sys/class/iommu"))
    except OSError:
        units = []
    groups = []
    try:
        for g in os.listdir(path("/sys/kernel/iommu_groups")):
            try:
                groups.append(read(f"/sys/kernel/iommu_groups/{g}/type").strip())
            except OSError:
                pass
    except OSError:
        pass
    identity = sum(1 for t in groups if t == "identity")
    passthrough_off = "iommu.passthrough=0" in args and "iommu.passthrough=1" not in args
    ok = bool(units) and bool(groups) and identity < len(groups) and passthrough_off
    return Result("iommu", "the IOMMU is on, without passthrough", ok,
                  f"{len(units)} IOMMU unit(s), {len(groups)} group(s), {identity} in passthrough (identity); "
                  f"iommu.passthrough=0 {'set' if passthrough_off else 'NOT set'} on the command line")


def check_lockdown():
    args = cmdline()
    try:
        state = read("/sys/kernel/security/lockdown").strip()
    except OSError as e:
        return Result("lockdown", "kernel lockdown (integrity) was enabled at boot", False, str(e))
    m = re.search(r"\[(\w+)\]", state)
    mode = m.group(1) if m else "?"
    at_boot = any(a in ("lockdown=integrity", "lockdown=confidentiality") for a in args)
    ok = mode in ("integrity", "confidentiality") and at_boot
    return Result("lockdown", "kernel lockdown (integrity) was enabled at boot", ok,
                  f"lockdown [{mode}], {'set' if at_boot else 'NOT set'} on the kernel command line")


def check_kexec():
    args = cmdline()
    try:
        v = read("/proc/sys/kernel/kexec_load_disabled").strip()
    except OSError as e:
        return Result("kexec", "kexec was disabled at boot", False, str(e))
    at_boot = "sysctl.kernel.kexec_load_disabled=1" in args
    ok = v == "1" and at_boot
    return Result("kexec", "kexec was disabled at boot", ok,
                  f"kexec_load_disabled={v}, {'set' if at_boot else 'NOT set'} on the kernel command line")


def check_bpf():
    try:
        lsms = read("/sys/kernel/security/lsm").strip().split(",")
    except OSError as e:
        return Result("bpf-lsm", "the BPF LSM is active", False, str(e))
    return Result("bpf-lsm", "the BPF LSM is active", "bpf" in lsms, "LSMs: " + ",".join(lsms))


CHECKS = (check_secure_boot, check_tpm, check_kernel, check_modules, check_sig_enforce, check_moks,
          check_measured_boot, check_iommu, check_lockdown, check_kexec, check_bpf)


def check(as_json):
    results = []
    for c in CHECKS:
        try:
            results.append(c())
        except Exception as e:  # one unreadable fact is reported, not a traceback instead of the report
            results.append(Result(c.__name__[6:].replace("_", "-"), c.__doc__ or c.__name__, None, f"error: {e}"))
    ok = all(r.ok is True for r in results)
    if as_json:
        print(json.dumps({"ready": ok, "checks": [r.json() for r in results]}, indent=2))
    else:
        for r in results:
            word = {True: "PASS", False: "FAIL", None: "????"}[r.ok]
            print(f"{word}  {r.requirement}: {r.detail}")
        print("ready: every requirement on Epic's published list for Easy Anti-Cheat Linux v2 passes, by this "
              "checker's reading. Whether a game's anti-cheat accepts this start was not observed" if ok else
              "not ready: at least one requirement on Epic's published list fails or could not be read. What Easy "
              "Anti-Cheat itself would do was not observed (see docs/nixos/anticheat.md)")
    return 0 if ok else 1


def oneshot(args):
    if args == [ENTRY] and check_secure_boot().ok:
        # Under Secure Boot shim verifies the game kernel against Universal Blue's certificate. Without it the start
        # would end in shim's refusal, not in the game entry, so nothing is written.
        enrolled = game_kernel_key_enrolled()
        if not enrolled:
            why = ("neither the MOK list nor the firmware's db could be read" if enrolled is None else
                   "Universal Blue's kernel certificate is not enrolled, so shim would refuse the game kernel")
            print(f"rime-anticheat: Secure Boot is on and {why}. Nothing was written.\n\n{TRUST}\n\n"
                  f"If you accept that, enrol it: {import_command()}", file=sys.stderr)
            return 4
    if os.geteuid() != 0:
        print("rime-anticheat: this writes the boot menu's one-shot variable on the ESP: run it with sudo",
              file=sys.stderr)
        return 3
    if not ONESHOT:
        print("rime-anticheat: this machine's boot menu is not Rime's (rime.boot is off); choose the entry in the "
              "boot menu instead", file=sys.stderr)
        return 3
    if args == [ENTRY] and HOOK:
        # The menu lists the entry only once it can start (rime-boot: rime-boot-entry-keys), and it was last written
        # at the last switch: after an enrolment it may not list it yet. Rewrite it first, as every switch does.
        r = subprocess.run(HOOK.split(" "))
        if r.returncode != 0:
            print(f"rime-anticheat: rewriting the boot menu failed (exit {r.returncode}); nothing was written",
                  file=sys.stderr)
            return r.returncode
    return subprocess.run([*ONESHOT.split(" "), "oneshot", *args]).returncode


def pin_age_days(today=None):
    import datetime
    d = datetime.date.fromisoformat(pin()["date"])
    return ((today or datetime.date.today()) - d).days


def status(as_json):
    """Whether the game entry can start here and what is missing; how old the pinned game kernel is."""
    p = pin()
    sb = check_secure_boot()
    enrolled = game_kernel_key_enrolled()
    try:
        entry = read("/etc/rime/boot-entry").strip() or "default"
    except OSError:
        entry = "default"
    age = pin_age_days()
    missing = []
    if sb.ok and not enrolled:
        missing.append("Secure Boot is on and Universal Blue's kernel certificate is "
                       + ("not readable in the MOK list or db" if enrolled is None else "not enrolled")
                       + ": the menu leaves the game entry out until it is")
    if not ONESHOT:
        missing.append("this machine's boot menu is not Rime's (rime.boot is off): no one-shot start")
    stale = age > STALE_DAYS
    doc = {"enabled": True, "running": entry, "kernel": p["kernelRelease"], "pinned": p["date"], "pin_age_days": age,
           "stale": stale, "secure_boot": sb.ok, "certificate_enrolled": enrolled, "can_start": not missing,
           "missing": missing}
    if as_json:
        print(json.dumps(doc, indent=2))
        return 0
    print(f"anti-cheat game entry: enabled; this start runs the {entry} entry")
    print(f"game kernel: {p['kernelRelease']}, pinned {p['date']} ({age} days ago)")
    if stale:
        print(f"WARNING: the game kernel is more than {STALE_DAYS} days old. The game entry gets no kernel security "
              "updates of its own: it moves only when Rime moves the pin. The default entry is not affected")
    print(f"Secure Boot: {'on' if sb.ok else 'off'} ({sb.detail}); Universal Blue's certificate: "
          + {True: "enrolled", False: "not enrolled", None: "unreadable"}[enrolled])
    if missing:
        for m in missing:
            print(f"missing: {m}")
        if sb.ok and not enrolled:
            print(f"\n{TRUST}\n\nIf you accept that, enrol it: {import_command()}")
    else:
        print("can start: sudo rime anticheat boot-once")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rime-anticheat", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pc = sub.add_parser("check", help="read-only: each EAC Linux v2 requirement, pass or fail")
    pc.add_argument("--json", action="store_true")
    sub.add_parser("boot-once", help="root: start the anti-cheat game kernel at the next start, once")
    sub.add_parser("cancel", help="root: withdraw a pending boot-once")
    ps = sub.add_parser("status", help="read-only: can the game entry start here, what is missing, pin age")
    ps.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        return check(a.json)
    if a.cmd == "status":
        return status(a.json)
    if a.cmd == "boot-once":
        return oneshot([ENTRY])
    return oneshot(["--clear"])


if __name__ == "__main__":
    sys.exit(main())
