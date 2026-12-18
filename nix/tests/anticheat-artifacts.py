"""checks.anticheat-artifacts: the anti-cheat entry's kernel stack, read out of what was built.

    python3 -I anticheat-artifacts.py ARGS.json

ARGS (nix/tests/anticheat.nix): kernel, kmods[], cert, rpms{akmods,nvidia}, rel, pin{...}, nvidiaVersion, initrd,
modulesTree. Each assertion prints one line; any failure exits 1. The mutants (nix/tests/anticheat.nix) run this
program on a tampered input and must fail.

  1. the image the entry boots is the vendor's: sha256 of bzImage == the digest kernel-core's RPM header records
     for /lib/modules/<rel>/vmlinuz == pin.vmlinuzSha256, and sbverify accepts it against Universal Blue's
     certificate (the certificate comes from ublue-os-akmods-addons and is checked against pin.certSha256);
  2. every in-tree module is the RPM's (sha256 per file against kernel-modules' header), and so is every file of
     each vendor kmod package against its kmod RPM;
  3. signers, read out of the modules (modinfo -F signer): every in-tree module by pin.inTreeSigner, every vendor
     kmod by pin.signer, each count non-zero; every vendor kmod's vermagic names <rel>;
  4. the NVIDIA kmod's version == the NVIDIA userspace the entry installs == pin.nvidia.driverVersion;
  5. what the system loads is still those bytes: every .ko in the entry's module tree (system.modulesTree) and in
     its initrd (after nixpkgs' module closure, which runs nuke-refs on each copy) has the RPM's sha256; non-zero.
"""
import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile

A = json.load(open(sys.argv[1]))
failures = []


def check(ok, what):
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        failures.append(what)


def sha(p, algo="sha256"):
    h = hashlib.new(algo)
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def same(p, digest):
    """p has the RPM header's file digest: SHA-256 (kernel RPMs) or MD5 (the kmod RPMs' headers carry MD5; the RPM
    files themselves are pinned by SHA-256 in pin.nix and the layer by its OCI digest)."""
    if digest is None:
        return False
    return sha(p, {64: "sha256", 32: "md5"}[len(digest)]) == digest


def is_ko(p):
    return p.endswith((".ko", ".ko.xz", ".ko.zst"))


def rpm_digests(rpm):
    """{path: sha256} of the regular files an RPM's header lists (rpm --dump: path size mtime digest mode ...)."""
    out = {}
    dump = subprocess.run(["rpm", "-qp", "--dump", rpm], check=True, capture_output=True, text=True).stdout
    for line in dump.splitlines():
        f = line.split(" ")
        if len(f) >= 5 and len(f[3]) in (32, 64) and int(f[4], 8) & 0o170000 == 0o100000:
            out[f[0]] = f[3]
    return out


def modinfo(field, p):
    return subprocess.run(["modinfo", "-F", field, p], check=True, capture_output=True, text=True).stdout.strip()


rel, pin = A["rel"], A["pin"]
mods = f"/lib/modules/{rel}"
akmods = A["rpms"]["akmods"]
nvrpms = A["rpms"]["nvidia"]
core = rpm_digests(glob.glob(f"{akmods}/kernel-core-*.rpm")[0])
modrpm = rpm_digests(glob.glob(f"{akmods}/kernel-modules-*.rpm")[0])
kmodrpm = {}
for r in glob.glob(f"{akmods}/kmod-*.rpm") + glob.glob(f"{nvrpms}/kmod-*.rpm"):
    kmodrpm.update(rpm_digests(r))
intreerpm = {**core, **modrpm}
want = {**intreerpm, **kmodrpm}

# 1. the image
img = os.path.join(A["kernel"], "bzImage")
d = sha(img)
check(d == core.get(f"{mods}/vmlinuz") == pin["vmlinuzSha256"],
      f"bzImage sha256 {d[:16]}... == kernel-core's header ({core.get(f'{mods}/vmlinuz', '?')[:16]}...) == pin")
check(sha(A["cert"]) == pin["certSha256"], "Universal Blue's certificate is the pinned one")
with tempfile.TemporaryDirectory() as t:
    pem = os.path.join(t, "ub.pem")
    subprocess.run(["openssl", "x509", "-inform", "DER", "-in", A["cert"], "-out", pem], check=True)
    r = subprocess.run(["sbverify", "--cert", pem, img], capture_output=True, text=True)
    check(r.returncode == 0 and "Signature verification OK" in r.stdout + r.stderr,
          f"sbverify --cert ublue-kernel bzImage: {(r.stdout + r.stderr).strip().splitlines()[-1:]}")

# 2. module bytes against the RPM headers
tree = os.path.join(A["kernel"], "lib", "modules", rel)
intree = sorted(p for p in glob.glob(f"{tree}/kernel/**/*.ko*", recursive=True) if is_ko(p))
bad = [p for p in intree if not same(p, intreerpm.get(mods + p[len(tree):]))]
check(len(intree) > 0 and not bad and len(intree) == sum(1 for k in intreerpm if k.endswith((".ko", ".ko.xz"))),
      f"{len(intree)} in-tree modules, each the kernel-modules RPM's bytes ({len(bad)} differ: {bad[:3]})")
# The kernel package alone must be loadable from: a game entry with no extra module package links this tree as it is.
try:
    with open(os.path.join(tree, "modules.dep")) as f:
        deps = sum(1 for line in f if line.strip())
except OSError:
    deps = 0
check(deps == len(intree), f"the kernel package's own modules.dep lists {deps} modules of {len(intree)}")
vendor = []
for k in A["kmods"]:
    vendor += sorted(p for p in glob.glob(f"{k}/lib/modules/{rel}/**/*.ko*", recursive=True) if is_ko(p))
bad = [p for p in vendor if not same(p, kmodrpm.get(mods + p.split(f"/lib/modules/{rel}", 1)[1]))]
check(len(vendor) > 0 and not bad, f"{len(vendor)} vendor kmods, each its RPM's bytes ({len(bad)} differ: {bad[:3]})")

# 3. signers and vermagic, read out of the modules
signers = {}
for p in intree:
    signers.setdefault(modinfo("signer", p), []).append(p)
check(list(signers) == [pin["inTreeSigner"]] and len(signers[pin["inTreeSigner"]]) == len(intree),
      f"in-tree signers: { {s: len(v) for s, v in signers.items()} }")
vsigners, vermagic = {}, set()
for p in vendor:
    vsigners.setdefault(modinfo("signer", p), []).append(p)
    vermagic.add(modinfo("vermagic", p).split()[0])
check(list(vsigners) == [pin["signer"]] and len(vsigners[pin["signer"]]) == len(vendor) > 0,
      f"vendor kmod signers: { {s: len(v) for s, v in vsigners.items()} }")
check(vermagic == {rel}, f"vendor kmod vermagic: {sorted(vermagic)}")

# 4. NVIDIA kmod == userspace
nv = [p for p in vendor if os.path.basename(p).startswith("nvidia.ko")]
kv = modinfo("version", nv[0]) if nv else None
check(kv == A["nvidiaVersion"] == pin["nvidiaDriverVersion"],
      f"NVIDIA kmod {kv} == userspace {A['nvidiaVersion']} == pin {pin['nvidiaDriverVersion']}")

# 5. what the system loads
mt = os.path.join(A["modulesTree"], "lib", "modules", rel)
loaded = sorted(p for p in glob.glob(f"{mt}/**/*.ko*", recursive=True) if is_ko(p))
bad = [p for p in loaded if not same(p, want.get(mods + p[len(mt):]))]
check(len(loaded) >= len(intree) + len(vendor) and not bad,
      f"system.modulesTree: {len(loaded)} modules, each the RPM's bytes ({len(bad)} differ: {bad[:3]})")
with tempfile.TemporaryDirectory() as t:
    raw = os.path.join(t, "initrd.cpio")
    with open(raw, "wb") as out:
        subprocess.run(["sh", "-c", f'zstd -dc "$0" 2>/dev/null || xz -dc "$0" 2>/dev/null || cat "$0"', A["initrd"]],
                       check=True, stdout=out)
    x = os.path.join(t, "x")
    os.makedirs(x)
    subprocess.run(["cpio", "-idm", "--quiet", "--no-absolute-filenames", "-F", raw], cwd=x, check=True)
    found = sorted(p for p in glob.glob(f"{x}/**/lib/modules/{rel}/**/*.ko*", recursive=True) if is_ko(p))
    bad = [p for p in found if not same(p, want.get(mods + p.split(f"/lib/modules/{rel}", 1)[1]))]
    check(len(found) > 0 and not bad,
          f"initrd: {len(found)} modules, each the RPM's bytes after nuke-refs ({len(bad)} differ: {bad[:3]})")
    # The entry requests the default entry's initrd modules less exactly initrdAbsent: every module it asks for must
    # be built in or in the initrd, and the absent ones must really be absent from the vendor tree.
    have = {os.path.basename(p) for p in found}
    missing, wrongly_absent = [], []
    for name in A["initrdRequested"]:
        r = subprocess.run(["modprobe", "--config", "/dev/null", "-d", A["modulesTree"], "-S", rel, "--show-depends",
                            name], capture_output=True, text=True)
        if r.returncode != 0:
            if name not in A["initrdAbsent"]:
                missing.append(name)
            continue
        if name in A["initrdAbsent"]:
            wrongly_absent.append(name)
        for line in r.stdout.splitlines():
            w = line.split()
            if w and w[0] == "insmod" and os.path.basename(w[1]) not in have:
                missing.append(f"{name} ({os.path.basename(w[1])})")
    check(not missing and not wrongly_absent,
          f"initrd: every requested module but {A['initrdAbsent']} is built in or present "
          f"(missing: {missing}; listed absent but present: {wrongly_absent})")

print(f"{len(failures)} failure(s)")
sys.exit(1 if failures else 0)
