#!/usr/bin/env python3
"""rime-anticheat: what Easy Anti-Cheat Linux v2 asks of the running system, one line per requirement, and the
one-shot start of the anti-cheat game kernel (docs/nixos/anticheat.md).

  rime-anticheat check [--json]   read-only. Exit 0 when every requirement passes, 1 when one fails or cannot be
                                  read (the event log needs root: run it with sudo for a full answer).
  rime-anticheat boot-once        root. The next start boots the game kernel entry once; the one after it the
                                  default entry (rime-boot oneshot: EFI/rime/boot.env, cleared by GRUB first).
  rime-anticheat cancel           root. Withdraws a pending boot-once.

The requirements are Epic's published list for EAC Linux v2. Two of them name keys ("signed with a well-known key",
"only well-known keys"); Epic publishes organisation names, not certificates, so the checker matches the subject of
each enrolled Machine Owner Key against those names. That is the checker's reading, not Epic's algorithm.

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
PIN = "@pin@"  # JSON: kernelRelease, vmlinuzSha256, signer, inTreeSigner, certSha256

ENTRY = "anticheat"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
SHIM_GUID = "605dab50-e046-4300-abb6-3dd810dd8b23"
DB_GUID = "d719b2cb-3d3a-4596-a3bc-dad00e67656f"  # EFI_IMAGE_SECURITY_DATABASE_GUID (db)
X509_GUID = bytes.fromhex("a159c0a5e494a74a87b5ab155c2bf072")  # EFI_CERT_X509_GUID, on-disk byte order

# Epic's list of well-known keys for EAC Linux v2, as organisation names, matched case-insensitively against a
# certificate's subject. "Fedora Secure Boot CA" is Red Hat's; Microsoft's is the UEFI CA.
WELL_KNOWN = (
    ("Canonical", re.compile(r"canonical", re.I)),
    ("Fedora Secure Boot CA", re.compile(r"fedora secure boot ca", re.I)),
    ("Universal Blue", re.compile(r"universal blue", re.I)),
    ("Debian", re.compile(r"debian", re.I)),
    ("openSUSE / SUSE", re.compile(r"suse", re.I)),
    ("Rocky", re.compile(r"rocky", re.I)),
    ("Microsoft UEFI CA", re.compile(r"microsoft", re.I)),
    ("AlmaLinux", re.compile(r"alma", re.I)),
)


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


def enrolled_moks():
    """Subjects of the Machine Owner Keys, or None when unreadable."""
    certs = mok_certs()
    return None if certs is None else [subject(c) for c in certs]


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


def well_known(subj):
    return next((name for name, rx in WELL_KNOWN if rx.search(subj)), None)


# ── the TPM event log ──

def event_log(data):
    """[(pcr, type, event bytes)] of a TCG2 crypto-agile event log (the kernel's binary_bios_measurements)."""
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
        for _ in range(count):
            (alg,) = struct.unpack_from("<H", data, i)
            i += 2 + sizes[alg]
        (esz,) = struct.unpack_from("<I", data, i)
        i += 4
        out.append((pcr, etype, data[i:i + esz]))
        i += esz
    return out


EV_IPL = 0x0D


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
    try:
        with open(os.path.realpath(path("/run/booted-system/kernel")), "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError as e:
        return Result("kernel", "the kernel is signed with a well-known key", None, f"cannot read the booted kernel: {e}")
    ok = digest == p["vmlinuzSha256"]
    return Result("kernel", "the kernel is signed with a well-known key", ok,
                  f"{rel}, Universal Blue's signed image (sha256 {digest[:16]}...)" if ok
                  else f"{rel}, but the booted image (sha256 {digest[:16]}...) is not Universal Blue's")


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
    moks = enrolled_moks()
    if moks is None:
        return Result("mok", "only well-known keys are enrolled (Machine Owner Keys)", None,
                      "MokListRT cannot be read")
    unknown = [m for m in moks if not well_known(m)]
    detail = "; ".join(f"{m} ({well_known(m) or 'NOT well-known'})" for m in moks) or "none enrolled"
    if unknown:
        detail += ". Every enrolled MOK is trusted for modules, so Epic requires all of them to be well-known: " \
                  "see docs/nixos/anticheat.md 'Keys'"
    return Result("mok", "only well-known keys are enrolled (Machine Owner Keys)", not unknown, detail)


def check_measured_boot():
    try:
        log = event_log(read("/sys/kernel/security/tpm0/binary_bios_measurements", "rb"))
    except PermissionError:
        return Result("measured-boot", "the boot loader measured the kernel and its command line", None,
                      "the TPM event log needs root: run `sudo rime anticheat check`")
    except (OSError, ValueError, KeyError, struct.error) as e:
        return Result("measured-boot", "the boot loader measured the kernel and its command line", False,
                      f"no readable TPM event log: {e}")
    cmd = [e for p, t, e in log if p == 8 and t == EV_IPL and e.startswith(b"kernel_cmdline: ")]
    files = [e for p, t, e in log if p == 9 and t == EV_IPL]
    ok = bool(cmd) and bool(files)
    last = cmd[-1].rstrip(b"\0").decode("utf-8", "replace") if cmd else ""
    return Result("measured-boot", "the boot loader measured the kernel and its command line", ok,
                  f"PCR 8: {len(cmd)} kernel command line(s), PCR 9: {len(files)} file(s)"
                  + (f"; last: {last[:120]}" if last else ""))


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
        print("ready: every requirement of Easy Anti-Cheat Linux v2 this machine can show passes" if ok else
              "not ready: Easy Anti-Cheat Linux v2 would refuse this start (see docs/nixos/anticheat.md)")
    return 0 if ok else 1


def oneshot(args):
    if args == [ENTRY] and check_secure_boot().ok:
        # Under Secure Boot shim verifies the game kernel against Universal Blue's certificate. Without it the start
        # would end in shim's refusal, not in the game entry, so nothing is written.
        enrolled = game_kernel_key_enrolled()
        if not enrolled:
            why = ("neither the MOK list nor the firmware's db could be read" if enrolled is None else
                   "Universal Blue's kernel certificate is not enrolled, so shim would refuse the game kernel")
            print(f"rime-anticheat: Secure Boot is on and {why}. Enrol it first: sudo mokutil --import "
                  "/etc/rime/anticheat/ub-kernel-signing.der, then confirm it in MokManager at the next start "
                  "(docs/nixos/anticheat.md, \"Keys\"). Nothing was written", file=sys.stderr)
            return 4
    if os.geteuid() != 0:
        print("rime-anticheat: this writes the boot menu's one-shot variable on the ESP: run it with sudo",
              file=sys.stderr)
        return 3
    if not ONESHOT:
        print("rime-anticheat: this machine's boot menu is not Rime's (rime.boot is off); choose the entry in the "
              "boot menu instead", file=sys.stderr)
        return 3
    return subprocess.run([*ONESHOT.split(" "), "oneshot", *args]).returncode


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rime-anticheat", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pc = sub.add_parser("check", help="read-only: each EAC Linux v2 requirement, pass or fail")
    pc.add_argument("--json", action="store_true")
    sub.add_parser("boot-once", help="root: start the anti-cheat game kernel at the next start, once")
    sub.add_parser("cancel", help="root: withdraw a pending boot-once")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        return check(a.json)
    if a.cmd == "boot-once":
        return oneshot([ENTRY])
    return oneshot(["--clear"])


if __name__ == "__main__":
    sys.exit(main())
