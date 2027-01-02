"""rime-migrate's D2 completion tests (bridge2): the installer's LUKS layout with /boot on its own partition, the
host.toml [boot] table start writes, the EFI grub.cfg shapes check reads, the signed payload manifest, the carry
preview check shows before start, key-export, and repair-e's archive of the trial's /composefs and /state.

Same loader as test_bridge.py: RIME_MIGRATE names the program under test (a mutant, in nix/tests/bridge.nix).
"""

import base64
import contextlib
import copy
import errno
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import os
import shutil
import signal
import stat
import struct
import subprocess
import tarfile
import tempfile
import time
import tomllib
import unittest

PROG = os.environ.get("RIME_MIGRATE", os.path.join(os.path.dirname(__file__), "..", "rime-bridge.py"))


def load():
    loader = importlib.machinery.SourceFileLoader("rime_bridge_d2", PROG)
    spec = importlib.util.spec_from_loader("rime_bridge_d2", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


B = load()
# Payload files must be root's (Payload, H1); the suite's own files are the uid that runs it.
B.PAYLOAD_OWNER = os.getuid()
GB = 10**9
ROOT_UUID = "3a7d2c10-7b4e-4a51-8d1c-a1a1a1a1a1a1"
LUKS_UUID = "5c0ffee0-1111-4222-8333-444455556666"
BOOT_UUID = "b007b007-0000-4000-8000-000000000b00"
RIME_ESP = "11111111-1111-4111-8111-111111111111"
WIN_ESP = "22222222-2222-4222-8222-222222222222"
# bootupd's grub-static-efi.cfg as the published image ships it (/usr/lib/bootupd/grub2-static/), byte for byte.
BOOTUPD_STATIC = """if [ -e (md/md-boot) ]; then
  # The search command might pick a RAID component rather than the RAID,
  # since the /boot RAID currently uses superblock 1.0.  See the comment in
  # the main grub.cfg.
  set prefix=md/md-boot
else
  if [ -f ${config_directory}/bootuuid.cfg ]; then
    source ${config_directory}/bootuuid.cfg
  fi
  if [ -n "${BOOT_UUID}" ]; then
    search --fs-uuid "${BOOT_UUID}" --set prefix --no-floppy
  else
    search --label boot --set prefix --no-floppy
  fi
fi
if [ -d ($prefix)/grub2 ]; then
  set prefix=($prefix)/grub2
  configfile $prefix/grub.cfg
else
  set prefix=($prefix)/boot/grub2
  configfile $prefix/grub.cfg
fi
boot
"""
GRUB2_STUB = ("search --no-floppy --root-dev-only --fs-uuid --set=dev {uuid}\nset prefix=($dev)/grub2\n"
              "export $prefix\nconfigfile $prefix/grub.cfg\n")
# A shape Rime does not know (what katana's \EFI\APEX\grub.cfg might be: a full menu with its own entries).
UNKNOWN_SHAPE = ("set timeout=5\ninsmod part_gpt\ninsmod btrfs\nmenuentry 'APEX-OS' {\n  search --label apex-root "
                 "--set root\n  linux /boot/vmlinuz root=LABEL=apex-root\n  initrd /boot/initramfs.img\n}\n")


def esp(dev, disk, partuuid, dirs, grub=None):
    return {"device": dev, "disk": disk, "partuuid": partuuid, "uuid": "AAAA-0000", "size": 1 << 30,
            "dirs": dirs, "loader_entries": [], "grub": grub or {}, "mounted": True, "top": ["EFI"]}


def luks_a():
    """The installer's LUKS layout (installer/rime-install): p1 ESP, p2 ext4 /boot (label rime-boot), p3 LUKS2 with
    btrfs rime-root inside; bootuuid.cfg names the ext4 /boot."""
    return {
        "mode": "live",
        "root": {"device": f"/dev/mapper/luks-{LUKS_UUID}", "disk": "/dev/vda", "fstype": "btrfs", "uuid": ROOT_UUID,
                 "label": "rime-root", "free_bytes": 60 * GB, "size_bytes": 80 * GB,
                 "luks": {"device": "/dev/vda3", "uuid": LUKS_UUID, "mapper": f"/dev/mapper/luks-{LUKS_UUID}"},
                 "usage": {"data_size": 30 * GB, "data_used": 18 * GB, "meta_size": 2 * GB, "meta_used": GB,
                           "unallocated": 48 * GB, "global_reserve": GB // 10, "data_ratio": 1.0, "meta_ratio": 2.0,
                           "mixed": False}},
        "boot": {"kind": "partition", "uuid": BOOT_UUID, "fstype": "ext4", "device": "/dev/vda2",
                 "grub_cfg_present": True, "sources_custom_cfg": True, "loader_link": "loader.0",
                 "custom_cfg_present": False},
        "ostree": {"booted": True, "composefs_native": False, "deployments": ["ostree/deploy/default/deploy/x.0"],
                   "store_bytes": 9 * GB},
        "home": {"path": "/var/home", "bytes": 1 * GB, "entries": 20000, "small_bytes": 10**7},
        "var_fsroot": "/ostree/deploy/default/var",
        "migration": {"phase": None, "state_dir": None, "files": [], "composefs_leftover": False, "trial_top": []},
        "signer": {"renamed_known": True, "evidence": "/usr/bin/rime"},
        "keymap": "us",
        "esps": [esp("/dev/vda1", "/dev/vda", RIME_ESP, ["BOOT", "fedora"],
                     {"fedora": {"grub_cfg": BOOTUPD_STATIC, "boot_uuid": BOOT_UUID}})],
        "nvram": {"available": True, "boot_current": "0001", "boot_order": ["0001"], "secure_boot": True,
                  "rime_key": "enrolled",
                  "entries": {"0001": {"label": "Fedora", "path": "\\EFI\\fedora\\shimx64.efi",
                                       "partuuid": RIME_ESP}}},
    }


def names(refusals):
    return [n for n, _ in refusals]


class LuksA(unittest.TestCase):
    def test_luks_a_is_bridged(self):
        c, refusals, notes = B.evaluate(luks_a())
        self.assertEqual((c["topology"], refusals), ("A", []))
        self.assertTrue(any(f"partition UUID={BOOT_UUID}" in n for n in notes), notes)

    def test_only_an_ext4_boot_partition(self):
        # the installer makes ext4; rime.rootfs ships ext4 support only, so anything else is refused by name
        f = luks_a()
        f["boot"]["fstype"] = "xfs"
        self.assertEqual(names(B.evaluate(f)[1]), ["boot-partition-fstype"])

    def test_boot_partition_without_uuid_refused(self):
        f = luks_a()
        f["boot"]["uuid"] = ""
        self.assertIn("boot-partition-fstype", names(B.evaluate(f)[1]))

    def test_chain_must_reach_the_boot_partition(self):
        # bootuuid.cfg naming the btrfs root (the plain layout) does not reach the ext4 /boot: refused, by name.
        f = luks_a()
        f["esps"][0]["grub"]["fedora"]["boot_uuid"] = ROOT_UUID
        self.assertEqual(names(B.evaluate(f)[1]), ["boot-chain-unverified"])

    def test_boot_table(self):
        self.assertEqual(B.boot_table(luks_a()),
                         {"layout": "custom-cfg", "device": f"UUID={BOOT_UUID}", "fstype": "ext4"})
        plain = luks_a()
        plain["boot"]["kind"] = "top-level-dir"
        self.assertEqual(B.boot_table(plain), {"layout": "custom-cfg"})

    def test_explain_names_the_partition(self):
        f = luks_a()
        c, r, n = B.evaluate(f)
        text = B.report(f, c, r, n, True)
        self.assertIn("/boot: partition /dev/vda2 ext4", text)
        self.assertIn("in LUKS /dev/vda3", text)


def esl(*certs, typ=None):
    """One EFI_SIGNATURE_LIST per certificate (owner GUID zero), as MokListRT and db hold them."""
    out = b""
    for c in certs:
        entry = b"\0" * 16 + c
        out += (typ or B.CERT_X509) + struct.pack("<III", 28 + len(entry), 0, len(entry)) + entry
    return out


class SecureBootKey(unittest.TestCase):
    """2026-12-19: a machine with Secure Boot on whose MokListRT held Fedora's CA and a third-party kernel key, and
    whose db held only Microsoft's: the Rime key was in neither, so NixOS's kernel would be refused after the commit.
    check reads both lists and refuses such a machine before anything is written."""

    RIME = b"0\x82rime-mok-certificate-der"
    OTHER = b"0\x82fedora-ca-certificate-der"

    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t)
        self.efi = os.path.join(self.t, "efivars")
        self.tab = os.path.join(self.t, "mok-variables")
        os.mkdir(self.efi)
        cert = os.path.join(self.t, "rime-mok.der")
        with open(cert, "wb") as f:
            f.write(self.RIME)
        saved = B.EFIVARS, B.MOK_VARIABLES, B.MOK_CERT
        B.EFIVARS, B.MOK_VARIABLES, B.MOK_CERT = self.efi, self.tab, cert
        self.addCleanup(lambda: setattr(B, "EFIVARS", saved[0]) or setattr(B, "MOK_VARIABLES", saved[1])
                        or setattr(B, "MOK_CERT", saved[2]))

    def var(self, name, guid, data, attrs=b"\x06\0\0\0"):
        with open(os.path.join(self.efi, f"{name}-{guid}"), "wb") as f:
            f.write(attrs + data)

    def sb(self, on):
        self.var("SecureBoot", B.EFI_GLOBAL, b"\x01" if on else b"\x00")

    def refused(self):
        f = luks_a()
        f["nvram"] = B.nvram_facts()
        return "secureboot-key-not-enrolled" in names(B.evaluate(f)[1])

    def test_the_measured_machine_is_refused(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER, b"0\x82third-party-kernel-key"))
        self.var("db", B.DB_GUID, esl(b"0\x82microsoft-uefi-ca"))
        self.assertEqual(B.rime_key_state(), "absent")
        self.assertTrue(self.refused())
        text = dict(B.evaluate(dict(luks_a(), nvram=B.nvram_facts()))[1])["secureboot-key-not-enrolled"]
        self.assertIn("mokutil --import", text)
        self.assertIn("turn Secure Boot off", text)

    def test_the_key_in_moklist_or_db_is_enough(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER, self.RIME))
        self.assertEqual(B.rime_key_state(), "enrolled")
        self.assertFalse(self.refused())
        os.unlink(os.path.join(self.efi, f"MokListRT-{B.SHIM_GUID}"))
        self.var("db", B.DB_GUID, esl(self.OTHER, self.RIME))
        self.assertEqual(B.rime_key_state(), "enrolled")
        self.assertFalse(self.refused())

    def test_a_list_split_over_numbered_variables_is_read_whole(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER))
        self.var("MokListRT1", B.SHIM_GUID, esl(self.RIME))
        self.assertEqual(B.rime_key_state(), "enrolled")

    def test_the_config_table_comes_first(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER))
        os.mkdir(self.tab)
        with open(os.path.join(self.tab, "MokListRT"), "wb") as f:
            f.write(esl(self.OTHER, self.RIME))
        self.assertEqual(B.rime_key_state(), "enrolled")

    def test_what_cannot_be_read_is_refused(self):
        self.sb(True)
        self.assertEqual(B.rime_key_state(), "unreadable")     # no list at all
        self.assertTrue(self.refused())
        self.var("MokListRT", B.SHIM_GUID, esl(self.RIME)[:-3])   # a list that does not parse
        self.assertEqual(B.rime_key_state(), "unreadable")
        self.assertTrue(self.refused())
        self.var("MokListRT", B.SHIM_GUID, esl(self.RIME))
        os.unlink(B.MOK_CERT)                                   # the image's own certificate missing
        self.assertEqual(B.rime_key_state(), "unreadable")
        self.assertTrue(self.refused())

    def test_a_hash_entry_is_not_the_certificate(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(hashlib.sha256(self.RIME).digest(), typ=b"\x26\x16\xc4\xc1" + b"\0" * 12))
        self.assertEqual(B.rime_key_state(), "absent")
        self.assertTrue(self.refused())

    def test_an_unreadable_secure_boot_variable_is_refused_by_name(self):
        # round 5 review: an efivarfs whose SecureBoot variable cannot be read must not skip the key check
        os.mkdir(os.path.join(self.efi, f"SecureBoot-{B.EFI_GLOBAL}"))    # open() raises IsADirectoryError
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER))
        nv = B.nvram_facts()
        self.assertIsNone(nv["secure_boot"])
        self.assertIn("SecureBoot", nv["secure_boot_error"])
        f = dict(luks_a(), nvram=nv)
        got = dict(B.evaluate(f)[1])
        self.assertIn("secureboot-unreadable", got)
        self.assertIn("mokutil --sb-state", got["secureboot-unreadable"])
        os.rmdir(os.path.join(self.efi, f"SecureBoot-{B.EFI_GLOBAL}"))
        self.var("SecureBoot", B.EFI_GLOBAL, b"")                          # the attributes and no value
        self.assertIn("secureboot-unreadable", names(B.evaluate(dict(luks_a(), nvram=B.nvram_facts()))[1]))
        os.unlink(os.path.join(self.efi, f"SecureBoot-{B.EFI_GLOBAL}"))   # absent: no Secure Boot to check
        nv = B.nvram_facts()
        self.assertNotIn("secure_boot_error", nv)
        self.assertNotIn("secureboot-unreadable", names(B.evaluate(dict(luks_a(), nvram=nv))[1]))

    def test_a_signature_size_of_zero_is_unreadable_not_a_crash(self):
        self.sb(True)
        for ssize in (0, 16):
            empty = B.CERT_X509 + struct.pack("<III", 28, 0, ssize)            # a list with no entries
            self.assertIsNone(B.esl_x509(empty), ssize)
            self.var("MokListRT", B.SHIM_GUID, empty + esl(self.RIME))
            self.assertEqual(B.rime_key_state(), "unreadable", ssize)
            self.assertTrue(self.refused())

    def test_absent_and_unreadable_say_different_things(self):
        self.sb(True)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER))
        absent = dict(B.evaluate(dict(luks_a(), nvram=B.nvram_facts()))[1])["secureboot-key-not-enrolled"]
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER)[:-3])
        unreadable = dict(B.evaluate(dict(luks_a(), nvram=B.nvram_facts()))[1])["secureboot-key-not-enrolled"]
        self.assertIn("were read, and the key is in neither", absent)
        self.assertIn("could not be read", unreadable)
        self.assertNotIn("could not be read", absent)
        self.assertNotIn("were read, and the key is in neither", unreadable)

    def test_the_paths_read_are_never_taken_from_the_environment(self):
        env = dict(os.environ, RIME_MIGRATE_EFIVARS=self.efi, RIME_MIGRATE_MOK_VARIABLES=self.tab)
        # -B: the child imports the program under test; bytecode next to it would land in the package's $out/bin
        r = subprocess.run(["python3", "-I", "-B", "-c", "import importlib.machinery as m, importlib.util as u, sys; "
                            "l = m.SourceFileLoader('b', sys.argv[1]); s = u.spec_from_loader('b', l); "
                            "b = u.module_from_spec(s); l.exec_module(b); print(b.EFIVARS); print(b.MOK_VARIABLES)",
                            PROG], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.split(), ["/sys/firmware/efi/efivars", "/sys/firmware/efi/mok-variables"])

    def test_secure_boot_off_is_not_refused(self):
        self.sb(False)
        self.var("MokListRT", B.SHIM_GUID, esl(self.OTHER))
        self.assertIsNone(B.nvram_facts()["rime_key"])
        self.assertFalse(self.refused())


class BootTable(unittest.TestCase):
    TABLE = {"layout": "custom-cfg", "device": f"UUID={BOOT_UUID}", "fstype": "ext4"}

    def test_merged_into_carrys_boot_table(self):
        # carry writes [boot] kernel_params (rd.luks.*) before [[luks]]; start's keys go INTO that table.
        carried = ('schema = 1\n\n[host]\nhostname = "lab"\n\n[boot]\nkernel_params = ["rd.luks.uuid=%s"]\n\n'
                   '[[luks]]\nname = "luks-%s"\ndevice = "UUID=%s"\n' % (LUKS_UUID, LUKS_UUID, LUKS_UUID))
        out = B.merge_boot_table(carried, self.TABLE)
        self.assertEqual(out.count("[boot]"), 1, out)
        t = tomllib.loads(out)
        self.assertEqual(t["boot"], dict(self.TABLE, kernel_params=[f"rd.luks.uuid={LUKS_UUID}"]))
        self.assertEqual(t["luks"][0]["name"], f"luks-{LUKS_UUID}")
        self.assertEqual(t["host"], {"hostname": "lab"})

    def test_written_over_carrys_file_keeps_it(self):
        """start's write keeps every table carry wrote (the lab's first encrypted run lost rd.luks.* here: the file
        was opened for writing, so truncated, before it was read)."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        ht = os.path.join(d, "host.toml")
        carried = ('schema = 1\n\n[host]\ntimezone = "Australia/Perth"\n\n[boot]\nkernel_params = ["rd.luks.uuid=%s"]\n\n'
                   '[[luks]]\nname = "luks-%s"\ndevice = "UUID=%s"\n' % (LUKS_UUID, LUKS_UUID, LUKS_UUID))
        with open(ht, "w") as f:
            f.write(carried)
        B.write_boot_table(ht, self.TABLE)
        with open(ht, "rb") as f:
            t = tomllib.load(f)
        self.assertEqual(t["boot"], dict(self.TABLE, kernel_params=[f"rd.luks.uuid={LUKS_UUID}"]))
        self.assertEqual(t["host"], {"timezone": "Australia/Perth"})
        self.assertEqual(t["luks"][0]["device"], f"UUID={LUKS_UUID}")
        self.assertEqual(oct(os.stat(ht).st_mode & 0o777), "0o644")
        self.assertEqual(os.listdir(d), ["host.toml"])

    def test_replaces_not_duplicates(self):
        out = B.merge_boot_table('[boot]\nlayout = "bls"\ndevice = "UUID=old"\n', self.TABLE)
        self.assertEqual(tomllib.loads(out)["boot"], self.TABLE)

    def test_no_boot_table_yet(self):
        out = B.merge_boot_table('schema = 1\n[host]\nhostname = "x"', {"layout": "custom-cfg"})
        self.assertEqual(tomllib.loads(out), {"schema": 1, "host": {"hostname": "x"}, "boot": {"layout": "custom-cfg"}})
        self.assertEqual(tomllib.loads(B.merge_boot_table("", {"layout": "custom-cfg"})),
                         {"boot": {"layout": "custom-cfg"}})


class GrubShape(unittest.TestCase):
    def test_bootupd_static(self):
        shape, target, missing, cmds = B.grub_shape(BOOTUPD_STATIC)
        self.assertEqual((shape, target, missing["bootupd-static"]), ("bootupd-static", None, []))
        self.assertIn("configfile", cmds)

    def test_grub2_stub(self):
        shape, target, _, _ = B.grub_shape(GRUB2_STUB.format(uuid=BOOT_UUID.upper()))
        self.assertEqual((shape, target), ("grub2-stub", BOOT_UUID))

    def test_stub_reaching_boot_is_verified(self):
        f = luks_a()
        f["esps"][0]["grub"]["fedora"] = {"grub_cfg": GRUB2_STUB.format(uuid=BOOT_UUID), "boot_uuid": None}
        self.assertEqual(B.evaluate(f)[1], [])
        f["esps"][0]["grub"]["fedora"]["grub_cfg"] = GRUB2_STUB.format(uuid=ROOT_UUID)
        self.assertEqual(names(B.evaluate(f)[1]), ["boot-chain-unverified"])

    def test_unknown_shape_is_explained(self):
        # PLAN open question 7: katana's real \EFI\APEX\grub.cfg is not known until P3. Whatever it holds, check must
        # say what it read and why it cannot verify the chain, never guess.
        f = luks_a()
        f["esps"].append(esp("/dev/nvme0n1p1", "/dev/nvme0n1", WIN_ESP, ["Boot", "Microsoft", "APEX"],
                             {"apex": {"grub_cfg": UNKNOWN_SHAPE, "boot_uuid": None}}))
        f["nvram"]["boot_current"] = "0000"
        f["nvram"]["entries"]["0000"] = {"label": "APEX-OS Primary", "path": "\\EFI\\APEX\\SHIMX64.EFI",
                                         "partuuid": WIN_ESP}
        f["migration"].update(phase="failed", state_dir="/var/lib/rime/boot-migrate")   # katana: E on base D
        c, refusals, notes = B.evaluate(f)
        self.assertEqual((c["topology"], c["base"]), ("E", "D"))
        self.assertEqual(names(refusals), ["boot-chain-unverified"])
        why = dict(refusals)["boot-chain-unverified"]
        for want in ("/dev/nvme0n1p1 \\EFI\\apex\\grub.cfg", "a shape Rime does not know", "commands set, insmod, "
                     "menuentry, search, linux, initrd", "bootupd-static needs source bootuuid.cfg",
                     "missing: search --fs-uuid <UUID>, configfile", "it begins: set timeout=5"):
            self.assertIn(want, why)
        ch = B.chain_read(f)
        self.assertEqual((ch["shape"], ch["dir"], ch["lines"]), ("unknown", "apex", 8))
        text = B.report(f, c, refusals, notes, True)
        self.assertIn("boot chain: NVRAM Boot0000 -> \\EFI\\APEX\\SHIMX64.EFI; reads /dev/nvme0n1p1 \\EFI\\apex\\grub.cfg "
                      "shape=unknown -> fs None", text)
        self.assertIn("boot-chain-unverified", text.split("boot chain:")[1].splitlines()[0])


# ── the signed payload ────────────────────────────────────────────────────────────────────────────────────────────

def ed_encode(p):
    zi = pow(p[2], B._P - 2, B._P)
    x, y = p[0] * zi % B._P, p[1] * zi % B._P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def ed_sign(seed, msg):
    """RFC 8032 §5.1.6 signing, for the tests only (the bridge never signs)."""
    h = hashlib.sha512(seed).digest()
    a = (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254)
    pub = ed_encode(B._ed_mul(a, B._ED_B))
    r = int.from_bytes(hashlib.sha512(h[32:] + msg).digest(), "little") % B._L
    big_r = ed_encode(B._ed_mul(r, B._ED_B))
    k = int.from_bytes(hashlib.sha512(big_r + pub + msg).digest(), "little") % B._L
    return pub, big_r + ((r + k * a) % B._L).to_bytes(32, "little")


TEST_SEED = hashlib.sha256(b"rime-bridge TEST key, throwaway, DO NOT TRUST").digest()
TEST_PUB = ed_sign(TEST_SEED, b"")[0]
TEST_KEY = "rime-test-1:" + base64.b64encode(TEST_PUB).decode()


def sign_manifest(raw, seed=TEST_SEED, name="rime-test-1", prefix=b""):
    """manifest.json.sig as the release writes it: the key name and the signature over the manifest's exact bytes."""
    return f"{name}:" + base64.b64encode(ed_sign(seed, prefix + raw)[1]).decode()


class Ed25519(unittest.TestCase):
    def test_rfc8032_vectors(self):
        h = bytes.fromhex
        # RFC 8032 §7.1 TEST 1 and TEST 2
        self.assertEqual(ed_sign(h("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"), b"")[0].hex(),
                         "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertTrue(B.ed25519_verify(
            h("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"), b"",
            h("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd2"
              "5bf5f0595bbe24655141438e7a100b")))
        pub2 = h("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig2 = h("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c"
                 "387b2eaeb4302aeeb00d291612bb0c00")
        self.assertTrue(B.ed25519_verify(pub2, h("72"), sig2))
        self.assertFalse(B.ed25519_verify(pub2, h("73"), sig2))
        self.assertFalse(B.ed25519_verify(pub2, h("72"), sig2[:63] + bytes([sig2[63] ^ 1])))
        # S >= L (malleability) is refused even though [S]B would still match
        s = int.from_bytes(sig2[32:], "little") + B._L
        self.assertFalse(B.ed25519_verify(pub2, h("72"), sig2[:32] + s.to_bytes(32, "little")))
        # S' = L - S makes [S']B = -(R + [k]A): the same y, the other x. Only the x comparison refuses it
        # (mutant ed25519-y-only).
        neg = (B._L - int.from_bytes(sig2[32:], "little")) % B._L
        self.assertFalse(B.ed25519_verify(pub2, h("72"), sig2[:32] + neg.to_bytes(32, "little")))

    def test_the_product_trusts_the_image_key_file(self):
        # The shipped program trusts the key file the bootc image carries (the readiness release), nothing compiled in.
        self.assertIsNone(B.TRUSTED_PAYLOAD_KEYS)
        self.assertEqual(B.PAYLOAD_KEY_FILE, "/usr/share/rime-os/trust/nixos-bridge-payload.pub")
        self.assertEqual(B.PAYLOAD_SIG, "manifest.json.sig")


class KeyFile(unittest.TestCase):
    """payload_keys(): the image's nixos-bridge-payload.pub, in the readiness release's format."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.f = os.path.join(self.d, "nixos-bridge-payload.pub")

    def tearDown(self):
        shutil.rmtree(self.d)

    def key(self, text):
        with open(self.f, "w") as f:
            f.write(text)
        try:
            return B.payload_keys(self.f), None
        except B.Refused as e:
            return None, e.name

    def test_good(self):
        self.assertEqual(self.key(TEST_KEY + "\n"), ((TEST_KEY,), None))

    def test_missing(self):
        with self.assertRaises(B.Refused) as cm:
            B.payload_keys(self.f)
        self.assertEqual(cm.exception.name, "payload-key-missing")

    def test_bad(self):
        self.assertEqual(self.key("rime-test-1:" + base64.b64encode(b"x" * 31).decode())[1], "payload-key-bad")
        self.assertEqual(self.key(TEST_KEY + "\n" + TEST_KEY + "\n")[1], "payload-key-bad")
        self.assertEqual(self.key("no colon here")[1], "payload-key-bad")

    def test_payload_checked_against_the_key_file(self):
        pl = os.path.join(self.d, "pl")
        make_payload(pl)
        with open(self.f, "w") as f:
            f.write(TEST_KEY + "\n")
        old = B.PAYLOAD_KEY_FILE
        B.PAYLOAD_KEY_FILE = self.f
        try:
            self.assertEqual(B.verify_payload(pl)["signed_by"], "rime-test-1")
            os.unlink(self.f)
            with self.assertRaises(B.Refused) as cm:
                B.verify_payload(pl)
            self.assertEqual(cm.exception.name, "payload-key-missing")
        finally:
            B.PAYLOAD_KEY_FILE = old


class SignedManifest(unittest.TestCase):
    RAW = b'{"toplevel": "/nix/store/' + b"a" * 32 + b'-nixos-system"}'

    def refused(self, sig, trusted=(TEST_KEY,), raw=None):
        with self.assertRaises(B.Refused) as cm:
            B.verify_manifest_signature(self.RAW if raw is None else raw, sig, trusted)
        return cm.exception.name

    def test_signed_by_trusted_key(self):
        self.assertEqual(B.verify_manifest_signature(self.RAW, sign_manifest(self.RAW), (TEST_KEY,)), "rime-test-1")

    def test_unsigned(self):
        self.assertEqual(self.refused(None), "payload-unsigned")
        self.assertEqual(self.refused("\n"), "payload-unsigned")

    def test_tampered(self):
        sig = sign_manifest(self.RAW)
        self.assertEqual(self.refused(sig, raw=self.RAW.replace(b"aaaa", b"aaab", 1)), "payload-signature-bad")
        self.assertEqual(self.refused(sig, raw=self.RAW + b" "), "payload-signature-bad")

    def test_untrusted_key(self):
        other = hashlib.sha256(b"someone else").digest()
        self.assertEqual(self.refused(sign_manifest(self.RAW, other, "rime-other-1")), "payload-key-untrusted")
        # the right name with another key's signature is a bad signature, not a trusted one
        self.assertEqual(self.refused(sign_manifest(self.RAW, other)), "payload-signature-bad")
        self.assertEqual(self.refused(sign_manifest(self.RAW), ("rime-other-1:" + TEST_KEY.split(":")[1],)),
                         "payload-key-untrusted")

    def test_exact_bytes_only(self):
        # The signature covers manifest.json's bytes and nothing else: one with any prefix (the domain-separated form
        # this branch first used) is not the readiness release's format and is refused.
        self.assertEqual(self.refused(sign_manifest(self.RAW, prefix=b"rime-bridge-payload-v1\n")),
                         "payload-signature-bad")

    def test_one_line(self):
        sig = sign_manifest(self.RAW)
        self.assertEqual(B.verify_manifest_signature(self.RAW, sig + "\n", (TEST_KEY,)), "rime-test-1")
        self.assertEqual(self.refused(sig + "\n" + sig + "\n"), "payload-signature-bad")

    def test_garbage(self):
        self.assertEqual(self.refused("rime-test-1:not base64!"), "payload-signature-bad")
        self.assertEqual(self.refused("rime-test-1:" + base64.b64encode(b"short").decode()), "payload-signature-bad")


def make_payload(d, sign=True, preview=None):
    os.makedirs(d, exist_ok=True)
    for n, data in (("store.tar.zst", b"store"), ("registration", b"reg")):
        with open(os.path.join(d, n), "wb") as f:
            f.write(data)
    m = {"toplevel": "/nix/store/" + "b" * 32 + "-nixos-system-rime", "nix": "/nix/store/" + "c" * 32 + "-nix-2.31",
         "store": {"file": "store.tar.zst", "sha256": hashlib.sha256(b"store").hexdigest()},
         "registration": {"file": "registration", "sha256": hashlib.sha256(b"reg").hexdigest()}}
    if preview:
        m["preview"] = {"file": "preview.tar", "sha256": B.sha256_file(preview)}
        shutil.copy(preview, os.path.join(d, "preview.tar"))
    raw = json.dumps(m, indent=1).encode()
    with open(os.path.join(d, "manifest.json"), "wb") as f:
        f.write(raw)
    if sign:
        with open(os.path.join(d, "manifest.json.sig"), "w") as f:
            f.write(sign_manifest(raw) + "\n")
    return m


class Payload(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_signed_payload_verifies(self):
        make_payload(self.d)
        man = B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(man["signed_by"], "rime-test-1")

    def test_unsigned_payload_refused(self):
        make_payload(self.d, sign=False)
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-unsigned")

    def test_a_payload_file_that_is_a_link_is_refused(self):
        # H1 (2026-12-16): never opened through a link, whatever it points at
        make_payload(self.d)
        real = os.path.join(self.d, "store.real")
        os.rename(os.path.join(self.d, "store.tar.zst"), real)
        os.symlink(real, os.path.join(self.d, "store.tar.zst"))
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-corrupt")
        self.assertIn("a link", str(cm.exception))

    def test_a_payload_file_someone_else_can_write_is_refused(self):
        # H1: a file another user owns (or may write) can be rewritten in place after it was hashed
        make_payload(self.d)
        owner = B.PAYLOAD_OWNER
        self.addCleanup(setattr, B, "PAYLOAD_OWNER", owner)
        B.PAYLOAD_OWNER = owner + 1
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-not-root-owned")
        B.PAYLOAD_OWNER = owner
        os.chmod(os.path.join(self.d, "registration"), 0o664)
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-not-root-owned")
        self.assertIn("registration", str(cm.exception))

    def test_store_swapped_after_signing(self):
        # the manifest still verifies, the file it names does not: the sha256 binds the store to the signature
        make_payload(self.d)
        with open(os.path.join(self.d, "store.tar.zst"), "wb") as f:
            f.write(b"evil")
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-corrupt")

    def test_manifest_edited_after_signing(self):
        make_payload(self.d)
        p = os.path.join(self.d, "manifest.json")
        m = json.loads(pathlib.Path(p).read_text())
        m["toplevel"] = "/nix/store/" + "d" * 32 + "-nixos-system-evil"
        with open(p, "w") as f:
            json.dump(m, f, indent=1)
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-signature-bad")

    def test_signed_toplevel_must_be_a_store_path(self):
        # Defence behind the signature: a signed manifest whose toplevel is not a /nix/store path is still refused
        # (start chroots into it and runs its activate) (mutant manifest-paths-unchecked).
        make_payload(self.d)
        p = os.path.join(self.d, "manifest.json")
        m = json.loads(pathlib.Path(p).read_text())
        m["toplevel"] = "/etc/../nix/store/" + "b" * 32 + "-x"
        raw = json.dumps(m, indent=1).encode()
        pathlib.Path(p).write_bytes(raw)
        pathlib.Path(self.d, "manifest.json.sig").write_text(sign_manifest(raw) + "\n")
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-corrupt")

    def test_no_key_file_refuses_every_payload(self):
        # The product with no nixos-bridge-payload.pub (a release before the key ships): nothing is installed.
        make_payload(self.d)
        old, B.PAYLOAD_KEY_FILE = B.PAYLOAD_KEY_FILE, os.path.join(self.d, "absent.pub")
        try:
            with self.assertRaises(B.Refused) as cm:
                B.verify_payload(self.d)
        finally:
            B.PAYLOAD_KEY_FILE = old
        self.assertEqual(cm.exception.name, "payload-key-missing")

    def test_old_signature_file_name_is_unsigned(self):
        make_payload(self.d)
        os.rename(os.path.join(self.d, "manifest.json.sig"), os.path.join(self.d, "manifest.sig"))
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.d, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-unsigned")


class Preview(unittest.TestCase):
    """check --explain --payload: the payload's own rime-hostlayer runs `carry --plan` by THIS system's python."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        tree = os.path.join(self.d, "tree")
        os.makedirs(os.path.join(tree, "system/sw/bin"))
        os.makedirs(os.path.join(tree, "system/etc/rime/hostlayer"))
        os.makedirs(os.path.join(tree, "system/etc/systemd/system"))
        for u in ("rime-migrate-good-boot.service", "rime-migrate-resync.service", "rime-migrate-first-login.service"):
            with open(os.path.join(tree, "system/etc/systemd/system", u), "w") as f:
                f.write("[Service]\n")
        with open(os.path.join(tree, "greetd-config.toml"), "w") as f:
            f.write("[terminal]\nvt = 1\n")
        # A stand-in rime-hostlayer that reports how it was run.
        with open(os.path.join(tree, "rime-hostlayer"), "w") as f:
            f.write("import json, os, sys\nprint('LEFT BEHIND (1; every entry is in report.json)')\n"
                    "print('ARGV ' + json.dumps(sys.argv[1:]))\n"
                    "print('GREETD ' + os.environ.get('RIME_GREETD_DEFAULT', ''))\n"
                    "print('ROOT-EMPTY ' + str(os.listdir(sys.argv[sys.argv.index('--root') + 1]) == []))\n")
        self.tar = os.path.join(self.d, "preview.tar")
        with tarfile.open(self.tar, "w") as tf:
            for n in sorted(os.listdir(tree)):
                tf.add(os.path.join(tree, n), n)
        self.payload = os.path.join(self.d, "payload")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_plan_only_with_the_old_cmdline(self):
        man = make_payload(self.payload, preview=self.tar)
        rc, text = B.carry_preview(self.payload, man, src="/nonexistent-src", cmdline="/nonexistent-cmdline")
        self.assertEqual(rc, 0, text)
        argv = json.loads(text.split("ARGV ", 1)[1].splitlines()[0])
        self.assertEqual(argv[0], "carry")
        self.assertIn("--plan", argv)
        self.assertEqual(argv[argv.index("--from") + 1], "/nonexistent-src")
        self.assertEqual(argv[argv.index("--cmdline") + 1], "/nonexistent-cmdline")
        self.assertTrue(argv[argv.index("--system") + 1].endswith("/system"))
        self.assertIn("greetd-config.toml", text.split("GREETD ", 1)[1].splitlines()[0])
        self.assertIn("ROOT-EMPTY True", text)
        self.assertIn("LEFT BEHIND", text)

    def test_masks_survive_and_specials_never_crash(self):
        """A NixOS etc/ holds unit masks: a dereferencing tar writes them as the /dev/null character device, a plain
        one as a link to /dev/null. Both come back as links to /dev/null; a fifo, another device and an absolute link
        elsewhere are left out and counted (the lab's first SB run crashed here with SpecialFileError)."""
        def member(name, kind, **kw):
            m = tarfile.TarInfo(name)
            m.type = kind
            for k, v in kw.items():
                setattr(m, k, v)
            return m
        with tarfile.open(self.tar, "a") as tf:
            tf.addfile(member("system/etc/systemd/system/apex-flathub-setup.service", tarfile.CHRTYPE, devmajor=1, devminor=3))
            tf.addfile(member("system/etc/systemd/system/other.service", tarfile.SYMTYPE, linkname="/dev/null"))
            tf.addfile(member("system/etc/fifo", tarfile.FIFOTYPE))
            tf.addfile(member("system/etc/zero", tarfile.CHRTYPE, devmajor=1, devminor=5))
            tf.addfile(member("system/etc/abs", tarfile.SYMTYPE, linkname="/etc/passwd"))
        out = os.path.join(self.d, "out")
        os.makedirs(out)
        masks, skipped = B.preview_extract(self.tar, out)
        self.assertEqual(sorted(masks), ["system/etc/systemd/system/apex-flathub-setup.service",
                                         "system/etc/systemd/system/other.service"])
        self.assertEqual(sorted(skipped), ["system/etc/abs", "system/etc/fifo", "system/etc/zero"])
        for n in masks:
            self.assertEqual(os.readlink(os.path.join(out, n)), "/dev/null")
        for n in skipped:
            self.assertFalse(os.path.lexists(os.path.join(out, n)))
        self.assertTrue(os.path.isfile(os.path.join(out, "rime-hostlayer")))
        man = make_payload(self.payload, preview=self.tar)
        rc, text = B.carry_preview(self.payload, man, src="/nonexistent-src", cmdline="/nonexistent-cmdline")
        self.assertEqual(rc, 0, text)
        self.assertIn("preview: 2 unit mask(s) kept as links to /dev/null, 3 special file(s) left out", text)

    def test_mask_never_written_through_a_link(self):
        """A mask whose directory is a link out of the extraction dir is left out, never created there."""
        outside = os.path.join(self.d, "outside")
        os.makedirs(outside)
        with tarfile.open(self.tar, "a") as tf:
            m = tarfile.TarInfo("system/escape/x.service")
            m.type, m.devmajor, m.devminor = tarfile.CHRTYPE, 1, 3
            tf.addfile(m)
        out = os.path.join(self.d, "out")
        os.makedirs(os.path.join(out, "system"))
        os.symlink(outside, os.path.join(out, "system/escape"))
        masks, skipped = B.preview_extract(self.tar, out)
        self.assertIn("system/escape/x.service", skipped)
        self.assertEqual(os.listdir(outside), [])

    def _with_fstab(self, text):
        tree = os.path.join(self.d, "fstab-tree")
        os.makedirs(os.path.join(tree, "system/etc"))
        with open(os.path.join(tree, "system/etc/fstab"), "w") as f:
            f.write(text)
        with tarfile.open(self.tar, "a") as tf:
            tf.add(os.path.join(tree, "system/etc/fstab"), "system/etc/fstab")
        return make_payload(self.payload, preview=self.tar)

    def test_fresh_install_boot_refused(self):
        """The payload of 2026.11.10.x: its system was the fresh-install toplevel, /boot = Rime's ESP in its fstab;
        a moved machine has no such partition and its first NixOS boot stopped in emergency mode."""
        man = self._with_fstab("# This is a generated file.\n"
                               "/dev/disk/by-label/rime-root / btrfs x-initrd.mount,subvol=@nixos,compress-force=zstd:3 0 0\n"
                               "/dev/disk/by-label/RIME-ESP /boot vfat umask=0077 0 2\n")
        with self.assertRaises(B.Refused) as cm:
            B.carry_preview(self.payload, man, src="/nonexistent-src", cmdline="/nonexistent-cmdline")
        self.assertEqual(cm.exception.name, "payload-boot-from-build")
        self.assertIn("RIME-ESP", str(cm.exception))

    def test_boot_spelled_otherwise_refused(self):
        """mount reads `/boot/`, `//boot`, `/./boot` as /boot (review of the first fix: only `/boot` was matched)."""
        for where in ("/boot/", "//boot", "/./boot", "/boot//"):
            self.assertEqual(B.fstab_mounts_boot(f"LABEL=RIME-ESP {where} vfat umask=0077 0 2\n"), "LABEL=RIME-ESP", where)
        for where in ("/bootx", "/boot/efi", "/boot\\040x", "/mnt/boot"):
            self.assertIsNone(B.fstab_mounts_boot(f"LABEL=X {where} vfat defaults 0 2\n"), where)
        self.assertIsNone(B.fstab_mounts_boot("#LABEL=RIME-ESP /boot vfat umask=0077 0 2\n/boot\n"))

    def test_boot_from_host_accepted(self):
        """A system whose fstab has no /boot line (rime.rootfs's generator mounts it from host.toml) is shown."""
        man = self._with_fstab("# /dev/disk/by-label/RIME-ESP /boot vfat umask=0077 0 2\n"
                               "/dev/disk/by-label/rime-root / btrfs x-initrd.mount,subvol=@nixos 0 0\n"
                               "/dev/disk/by-label/rime-root /mnt/rime-top btrfs subvolid=5 0 0\n"
                               "/dev/disk/by-label/rime-root /boot/efi btrfs subvolid=5 0 0\n")
        rc, text = B.carry_preview(self.payload, man, src="/nonexistent-src", cmdline="/nonexistent-cmdline")
        self.assertEqual(rc, 0, text)
        self.assertIn("LEFT BEHIND", text)

    def test_a_payload_built_before_the_move_units_is_refused(self):
        """H2/H3 live in the new system: a payload without the resync, the first-login wait or the good-boot count
        is refused by name, each missing unit named, before anything is written."""
        for gone in ("rime-migrate-resync.service", "rime-migrate-first-login.service",
                     "rime-migrate-good-boot.service"):
            with self.subTest(gone=gone):
                tar = os.path.join(self.d, "old-preview.tar")
                with tarfile.open(self.tar) as src, tarfile.open(tar, "w") as dst:
                    for m in src.getmembers():
                        if not m.name.endswith("/" + gone):
                            dst.addfile(m, src.extractfile(m) if m.isfile() else None)
                shutil.rmtree(self.payload, ignore_errors=True)
                man = make_payload(self.payload, preview=tar)
                with self.assertRaises(B.Refused) as cm:
                    B.carry_preview(self.payload, man, src="/nonexistent-src", cmdline="/nonexistent-cmdline")
                self.assertEqual(cm.exception.name, "payload-without-move-units")
                self.assertIn(gone, str(cm.exception))

    def test_no_preview_refused_by_name(self):
        man = make_payload(self.payload)
        with self.assertRaises(B.Refused) as cm:
            B.carry_preview(self.payload, man)
        self.assertEqual(cm.exception.name, "payload-no-preview")

    def test_preview_tar_is_signed_too(self):
        make_payload(self.payload, preview=self.tar)
        with open(os.path.join(self.payload, "preview.tar"), "ab") as f:
            f.write(b"\0" * 512)
        with self.assertRaises(B.Refused) as cm:
            B.verify_payload(self.payload, (TEST_KEY,))
        self.assertEqual(cm.exception.name, "payload-corrupt")


# ── key-export ───────────────────────────────────────────────────────────────────────────────────────────────────

class FakeRun:
    """B.run with cryptsetup faked (luksHeaderBackup writes a file, luksDump prints a UUID); the rest runs for real."""

    def __init__(self, dump_uuid):
        self.calls, self.dump_uuid, self.real = [], dump_uuid, B.run

    def __call__(self, cmd, check=True, capture=True, **kw):
        self.calls.append(list(cmd))
        if cmd[0] == "cryptsetup" and cmd[1] == "luksHeaderBackup":
            with open(cmd[cmd.index("--header-backup-file") + 1], "wb") as f:
                f.write(b"LUKS\xba\xbe" + b"\0" * 64)
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[0] == "cryptsetup" and cmd[1] == "luksDump":
            return B.subprocess.CompletedProcess(cmd, 0, f"LUKS header information\nVersion: 2\nUUID: {self.dump_uuid}\n", "")
        if cmd[0] == "tar":
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        return self.real(cmd, check=check, capture=capture, **kw)


class KeyExport(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.keys = os.path.join(self.d, "rime-backup")
        os.makedirs(os.path.join(self.keys, "keys"))
        os.makedirs(os.path.join(self.keys, "recipients"))
        with open(os.path.join(self.keys, "keys/1000.key"), "w") as f:
            f.write("AGE-SECRET-KEY-TEST\n")
        with open(os.path.join(self.keys, "recipients/1000.pub"), "w") as f:
            f.write("age1test\n")
        self.saved = (B.run, B.BACKUP_KEYS_ROOT)
        B.BACKUP_KEYS_ROOT = self.keys

    def tearDown(self):
        B.run, B.BACKUP_KEYS_ROOT = self.saved
        shutil.rmtree(self.d)

    def test_header_and_keys(self):
        B.run = FakeRun(LUKS_UUID)
        dest = os.path.join(self.d, "out")
        man = B.export_keys(dest, luks_a())
        self.assertIn(["cryptsetup", "luksHeaderBackup", "/dev/vda3", "--header-backup-file",
                       os.path.join(dest, "luks-header.img")], B.run.calls)
        self.assertIn(["cryptsetup", "luksDump", os.path.join(dest, "luks-header.img")], B.run.calls)
        self.assertEqual(man["luks"]["uuid"], LUKS_UUID)
        self.assertEqual(sorted(man["backup_keys"]), ["keys/1000.key", "recipients/1000.pub"])
        self.assertEqual(pathlib.Path(dest, "rime-backup/keys/1000.key").read_text(), "AGE-SECRET-KEY-TEST\n")
        self.assertEqual(os.stat(dest).st_mode & 0o777, 0o700)
        readme = pathlib.Path(dest, "README.txt").read_text()
        self.assertIn("recovery key", readme)
        self.assertIn("luksHeaderRestore", readme)
        self.assertEqual(json.loads(pathlib.Path(os.path.join(dest, "keys.json")).read_text())["luks"]["sha256"],
                         B.sha256_file(os.path.join(dest, "luks-header.img")))

    def test_header_read_back_must_name_the_volume(self):
        B.run = FakeRun("00000000-0000-4000-8000-000000000000")
        with self.assertRaises(B.Failed):
            B.export_keys(os.path.join(self.d, "out"), luks_a())

    def test_plain_root_has_no_header(self):
        B.run = FakeRun(LUKS_UUID)
        f = luks_a()
        f["root"]["luks"] = None
        man = B.export_keys(os.path.join(self.d, "out"), f)
        self.assertIsNone(man["luks"])
        self.assertFalse(any(c[0] == "cryptsetup" for c in B.run.calls))

    def test_start_backup_exports_the_keys(self):
        B.run = FakeRun(LUKS_UUID)
        home = os.path.join(self.d, "home")
        os.makedirs(os.path.join(home, "alex"))
        with open(os.path.join(home, "alex/note.txt"), "w") as f:
            f.write("hi\n")
        dest = os.path.join(self.d, "backup")
        os.makedirs(dest)
        out = B.do_backup(dest, luks_a(), home)
        self.assertTrue(os.path.isfile(os.path.join(out, "keys/luks-header.img")))
        self.assertTrue(os.path.isfile(os.path.join(out, "keys/rime-backup/recipients/1000.pub")))
        self.assertTrue(os.path.isfile(os.path.join(out, "RESTORE-TESTED")))


# ── repair-e: the trial's /composefs and /state ─────────────────────────────────────────────────────────────────

class ArchiveTrialTop(unittest.TestCase):
    ARCH = "ostree/deploy/default/var/lib/rime/boot-migrate/archive-T"

    def setUp(self):
        self.top = tempfile.mkdtemp()
        for rel, data in (("composefs/images/aa", b"image"), ("composefs/repo/objects/x", b"obj"),
                          ("state/deploy/abc/etc/hostname", b"trial\n"), ("state/deploy/abc/var/user-file", b"mine")):
            p = os.path.join(self.top, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
        os.symlink("images/aa", os.path.join(self.top, "composefs/link"))
        os.makedirs(os.path.join(self.top, "ostree/deploy/default/var/lib/rime/boot-migrate"))
        self.before = B.tree_sums(self.top, ["composefs", "state"])
        self.saved = os.rename

    def tearDown(self):
        os.rename = self.saved
        shutil.rmtree(self.top)

    def check_moved(self, moved, how):
        self.assertEqual([(m["name"], m["how"]) for m in moved], [("composefs", how), ("state", how)])
        self.assertFalse(os.path.lexists(os.path.join(self.top, "composefs")))
        self.assertFalse(os.path.lexists(os.path.join(self.top, "state")))
        after = B.tree_sums(os.path.join(self.top, self.ARCH), ["composefs", "state"])
        self.assertEqual(after, self.before)
        self.assertEqual(moved[1]["to"], "/" + self.ARCH + "/state")

    def test_moved_not_deleted(self):
        self.check_moved(B.archive_trial_top(self.top, self.ARCH), "renamed")

    def test_across_subvolumes_copied_then_removed(self):
        def exdev(src, dst):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        os.rename = exdev
        self.check_moved(B.archive_trial_top(self.top, self.ARCH), "copied (reflink), compared, original removed")

    def test_nothing_there(self):
        shutil.rmtree(os.path.join(self.top, "composefs"))
        shutil.rmtree(os.path.join(self.top, "state"))
        self.assertEqual(B.archive_trial_top(self.top, self.ARCH), [])

    def test_existing_archive_is_never_overwritten(self):
        os.makedirs(os.path.join(self.top, self.ARCH, "composefs"))
        with self.assertRaises(B.Failed):
            B.archive_trial_top(self.top, self.ARCH)
        self.assertTrue(os.path.isdir(os.path.join(self.top, "composefs/images")))

    def test_leftover_trees_keep_repair_pending(self):
        f = luks_a()
        f["migration"] = {"phase": "failed", "state_dir": "/var/lib/rime/boot-migrate", "files": ["phase"],
                          "composefs_leftover": True, "trial_top": ["composefs", "state"]}
        self.assertEqual(B.trial_leftovers(f)["top"], ["composefs", "state"])
        c, refusals, notes = B.evaluate(f)
        self.assertEqual(c["topology"], "E")
        self.assertIn("e-repair-pending", [n for n, _ in refusals])
        self.assertTrue(any("/composefs (btrfs top level)" in n and "/state" in n for n in notes), notes)



# ── the commands: check, start and key-export call their gates (not only the helpers do) ─────────────────────────

class Commands(unittest.TestCase):
    """cmd_start verifies the payload's signature before it mounts or writes anything; cmd_check refuses when the
    carry preview fails; cmd_key_export refuses the disk whose keys it exports. Mutants start-unverified,
    check-carry-refusal-dropped, key-export-same-disk (nix/tests/bridge.nix)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.keyfile = os.path.join(self.d, "nixos-bridge-payload.pub")
        pathlib.Path(self.keyfile).write_text(TEST_KEY + "\n")
        self.saved = {n: getattr(B, n) for n in ("gather", "collect_live", "backup_facts", "PAYLOAD_KEY_FILE",
                                                  "mount", "run", "STATE", "BACKUP_KEYS_ROOT", "wait_units",
                                                  "RUN_DIR", "take_inhibitor")}
        B.take_inhibitor = lambda: self.fail("start took the inhibitor before the payload was verified")
        B.PAYLOAD_KEY_FILE = self.keyfile
        B.STATE = os.path.join(self.d, "state")
        B.RUN_DIR = os.path.join(self.d, "run")
        B.BACKUP_KEYS_ROOT = os.path.join(self.d, "no-backup-keys")
        self.facts = luks_a()
        self.facts["existing_subvols"] = []
        self.facts["backup"] = {"path": os.path.join(self.d, "backup"), "exists": True, "disk": "/dev/vdc",
                                "free_bytes": 100 * GB}
        B.gather = lambda a: copy.deepcopy(self.facts)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def forbid_writes(self):
        def touched(*a, **k):
            raise AssertionError(f"start touched the machine before the payload was verified: {a}")
        B.mount = B.run = B.wait_units = touched

    def start(self, payload):
        a = B.argparse.Namespace(cmd="start", yes=True, backup=self.facts["backup"]["path"], payload=payload, disk=[])
        with self.assertRaises(B.Refused) as cm, contextlib.redirect_stdout(io.StringIO()):
            B.cmd_start(a)
        self.assertFalse(os.path.exists(B.STATE), "start wrote its state before the payload was verified")
        return cm.exception.name

    def test_start_refuses_an_unsigned_payload(self):
        p = os.path.join(self.d, "payload")
        make_payload(p, sign=False)
        self.forbid_writes()
        self.assertEqual(self.start(p), "payload-unsigned")

    def test_start_refuses_a_payload_signed_by_another_key(self):
        p = os.path.join(self.d, "payload")
        make_payload(p, sign=False)
        raw = pathlib.Path(p, "manifest.json").read_bytes()
        other = hashlib.sha256(b"another TEST key").digest()
        pathlib.Path(p, "manifest.json.sig").write_text(sign_manifest(raw, seed=other, name="rime-other-1") + "\n")
        self.forbid_writes()
        self.assertEqual(self.start(p), "payload-key-untrusted")

    def test_start_refuses_a_tampered_payload(self):
        p = os.path.join(self.d, "payload")
        make_payload(p)
        with open(os.path.join(p, "manifest.json"), "ab") as f:
            f.write(b" ")
        self.forbid_writes()
        self.assertEqual(self.start(p), "payload-signature-bad")

    def test_start_refuses_a_payload_without_the_left_behind_report(self):
        # Signed and intact, but no preview.tar: start must not begin without showing what stays behind (D2).
        p = os.path.join(self.d, "payload")
        make_payload(p)
        self.forbid_writes()
        self.assertEqual(self.start(p), "payload-no-preview")

    def preview(self, rc):
        tree = os.path.join(self.d, f"tree{rc}")
        os.makedirs(os.path.join(tree, "system/etc/systemd/system"))
        for u in B.MOVE_UNITS:
            pathlib.Path(tree, "system/etc/systemd/system", u).write_text("[Service]\n")
        pathlib.Path(tree, "greetd-config.toml").write_text("[terminal]\nvt = 1\n")
        pathlib.Path(tree, "rime-hostlayer").write_text(
            f"import sys\nprint('LEFT BEHIND (1; every entry is in report.json)')\nsys.exit({rc})\n")
        tar = os.path.join(self.d, f"preview{rc}.tar")
        with tarfile.open(tar, "w") as tf:
            for n in sorted(os.listdir(tree)):
                tf.add(os.path.join(tree, n), n)
        p = os.path.join(self.d, f"payload{rc}")
        make_payload(p, preview=tar)
        return p

    def check(self, payload):
        a = B.argparse.Namespace(cmd="check", explain=True, json=False, backup=None, disk=[], payload=payload)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_check(a)
        return rc, out.getvalue()

    def test_check_shows_the_left_behind_report(self):
        rc, out = self.check(self.preview(0))
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertIn("LEFT BEHIND", out)

    def test_check_json_with_a_payload_prints_only_the_report(self):
        # rime-nixos-move parses `check --json --payload DIR` stdout as one JSON document. Measured in a VM
        # (2026-12-14): the payload's "signed by" line came first, and every automatic move stopped at check-failed.
        p = os.path.join(self.d, "payload")
        make_payload(p)
        a = B.argparse.Namespace(cmd="check", explain=False, json=True, backup=None, disk=[], payload=p)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = B.cmd_check(a)
        self.assertEqual(rc, B.EXIT_OK, out.getvalue())
        report = json.loads(out.getvalue())
        self.assertEqual(report["refusals"], [])
        self.assertIn("signed by", err.getvalue())

    def test_check_refuses_when_the_carry_plan_fails(self):
        rc, out = self.check(self.preview(4))
        self.assertEqual(rc, B.EXIT_REFUSED, out)
        self.assertIn("carry-refused", out)
        self.assertIn("LEFT BEHIND", out)

    def key_export(self, disk):
        B.collect_live = lambda: luks_a()
        B.backup_facts = lambda p, devs=None: {"path": p, "exists": True, "disk": disk, "free_bytes": 100 * GB}
        B.run = FakeRun(LUKS_UUID)
        with contextlib.redirect_stdout(io.StringIO()):
            return B.cmd_key_export(B.argparse.Namespace(cmd="key-export", to=self.d))

    def test_key_export_refuses_the_disk_it_exports_from(self):
        with self.assertRaises(B.Refused) as cm:
            self.key_export("/dev/vda")
        self.assertEqual(cm.exception.name, "backup-same-disk")
        self.assertFalse([n for n in os.listdir(self.d) if n.startswith("rime-keys-")])

    def test_key_export_to_another_disk(self):
        self.assertEqual(self.key_export("/dev/vdc"), B.EXIT_OK)
        out = [n for n in os.listdir(self.d) if n.startswith("rime-keys-")]
        self.assertEqual(len(out), 1)
        self.assertTrue(os.path.isfile(os.path.join(self.d, out[0], "luks-header.img")))


class GoodBoots(unittest.TestCase):
    """H3 at the fallback: NixOS's good-boots.json counts only once a person logged in there (first-login.json)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved = {n: getattr(B, n) for n in ("undo_facts", "mount", "run", "RUN_DIR")}
        B.RUN_DIR = self.d
        B.undo_facts = lambda: {"mode": "live", "root": {"device": "/dev/vda3", "luks": None}}
        self.mounts = []
        B.mount = lambda *a: self.mounts.append(a)
        B.run = lambda cmd, **k: B.subprocess.CompletedProcess(cmd, 0, "", "")
        self.nb = os.path.join(self.d, "top", "@nixos", "var/lib/rime/nixos-bridge")
        os.makedirs(self.nb)
        pathlib.Path(self.nb, "good-boots.json").write_text(json.dumps({"boots": ["2026-12-16T10:00:00+00:00"]}))

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def test_a_start_nobody_logged_in_to_is_not_a_good_one(self):
        self.assertEqual(B.nixos_good_boots(), [])
        self.assertIn("ro,subvolid=5", self.mounts[0])
        pathlib.Path(self.nb, "first-login.json").write_text("{}")
        self.assertEqual(B.nixos_good_boots(), ["2026-12-16T10:00:00+00:00"])


class Inhibitor(unittest.TestCase):
    """M7: the lock against sleep and shutdown, with a stand-in systemd-inhibit on PATH (never this machine's logind).
    The stand-in records its arguments, lists the lock only when told to, and runs the holder command it is given."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.environ["PATH"]
        self.log = os.path.join(self.d, "calls")
        self.listed = os.path.join(self.d, "listed")
        stub = os.path.join(self.d, "systemd-inhibit")
        pathlib.Path(stub).write_text(f"""#!/bin/sh
printf '%s\\n' "$*" >> {self.log}
if [ "$1" = --list ]; then
    [ -f {self.listed} ] && echo "Rime OS 0 root 1 rime-migrate sleep:shutdown {B.INHIBIT_WHY} block"
    exit 0
fi
while [ "$#" -gt 1 ]; do shift; done
exec "$1"
""")
        os.chmod(stub, 0o755)
        os.environ["PATH"] = f"{self.d}:{self.path}"
        self.sleep = B.time.sleep

    def tearDown(self):
        os.environ["PATH"] = self.path
        B.time.sleep = self.sleep
        shutil.rmtree(self.d)

    def test_the_lock_is_held_while_this_process_holds_it_and_named(self):
        pathlib.Path(self.listed).write_text("")
        holder = B.take_inhibitor()
        try:
            self.assertIsNone(holder.poll(), "the holder ended while the start still needs the lock")
            # the holder and the --list run side by side: either can log first, so wait for the holder's line
            for _ in range(300):
                calls = pathlib.Path(self.log).read_text().splitlines()
                if any(not c.startswith("--list") for c in calls):
                    break
                time.sleep(0.1)
            lists = [c for c in calls if c.startswith("--list")]
            takes = [c for c in calls if not c.startswith("--list")]
            self.assertEqual(lists, ["--list --no-pager --no-legend"])
            self.assertEqual(len(takes), 1, calls)
            first = takes[0]
            for part in ("--what=sleep:shutdown:idle:handle-lid-switch", "--mode=block", B.INHIBIT_WHY):
                self.assertIn(part, first)
        finally:
            B.release_inhibitor(holder)
        self.assertIsNotNone(holder.poll(), "the holder outlived its release")

    def test_no_lock_listed_is_a_refusal(self):
        B.time.sleep = lambda s: None
        with self.assertRaises(B.Refused) as e:
            B.take_inhibitor()
        self.assertEqual(e.exception.name, "no-inhibitor")


class ReadOnlyBoot:
    """BDIR as the kernel treats a filesystem mounted read-only: a write under it raises EROFS until the program
    remounts it (B.run is the seam). STUCK: a device that cannot be written."""

    def __init__(self, bdir, calls, stuck=False):
        self.bdir, self.calls, self.stuck, self.ro = bdir, calls, stuck, True
        self.RW = ["mount", "-o", "remount,rw", bdir]
        self.RO = ["mount", "-o", "remount,ro", bdir]

    def run(self, cmd, **kw):
        if list(cmd) not in (self.RW, self.RO):
            return self.inner(cmd, **kw)
        self.calls.append(("run", tuple(cmd)))
        if self.stuck:
            return B.subprocess.CompletedProcess(cmd, 32, "", "write-protected")
        self.ro = list(cmd) == self.RO
        return B.subprocess.CompletedProcess(cmd, 0, "", "")

    def guard(self, path):
        if self.ro and str(path).startswith(self.bdir + "/"):
            raise OSError(30, "Read-only file system", str(path))

    def open(self, path, mode="r", *a, **k):
        if set(mode) & set("wax+"):
            self.guard(path)
        return open(path, mode, *a, **k)

    def __enter__(self):
        self.inner, self.was = B.run, B.read_only
        self.real = {n: getattr(os, n) for n in ("replace", "unlink")}
        B.run, B.open = self.run, self.open
        B.read_only = lambda p: self.ro if p == self.bdir else False
        for n, f in self.real.items():
            setattr(os, n, lambda p, *a, _f=f, **k: (self.guard(p), _f(p, *a, **k))[1])
        return self

    def __exit__(self, *exc):
        for n, f in self.real.items():
            setattr(os, n, f)
        B.run, B.read_only = self.inner, self.was
        del B.open
        return False


class StartRecord(unittest.TestCase):
    """The start record (STATE/state.json): every step after it exists is inside the rollback, so a start that fails in
    the backup, while masking the old side or at the first fsck gate unmasks what it masked and records `rolled back`;
    check and start both refuse over a record that neither finished nor rolled back. Mutants start-early-steps-outside-
    rollback, check-ignores-start-record (nix/tests/bridge.nix)."""

    NAMES = ("gather", "PAYLOAD_KEY_FILE", "mount", "run", "STATE", "RUN_DIR", "wait_units", "do_backup",
             "mask_old_side", "unmask_old_side", "fsck_gate", "containment_snapshot", "carry_preview", "boot_had",
             "undo_boot", "test_restore_point", "chroot", "first_activation", "loader_esp", "boot_env_set",
             "verify_secureboot", "menu_kernels", "take_inhibitor", "read_only")

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved = {n: getattr(B, n) for n in self.NAMES}
        self.inhibitors = []
        test = self

        class Holder:   # what release_inhibitor ends: the pipe the holder reads, then the holder
            class stdin:
                @staticmethod
                def close():
                    test.inhibitors.append("released")

            @staticmethod
            def wait(timeout=None):
                return 0
        B.take_inhibitor = lambda: self.inhibitors.append("taken") or Holder
        self.verified = []
        B.verify_secureboot = lambda p, cert=None: self.verified.append(p) or {"path": p, "sha256": "0" * 64,
                                                                                 "signature": 0}
        B.read_only = lambda p: False   # never asks about (or remounts) the /boot of the machine running this
        B.menu_kernels = lambda bdir: [os.path.join(bdir, "rime/nixos/k-bzImage.efi")]
        keyfile = os.path.join(self.d, "nixos-bridge-payload.pub")
        pathlib.Path(keyfile).write_text(TEST_KEY + "\n")
        B.PAYLOAD_KEY_FILE = keyfile
        B.STATE = os.path.join(self.d, "state")
        B.RUN_DIR = os.path.join(self.d, "run")
        self.facts = luks_a()
        self.facts["existing_subvols"] = []
        self.facts["backup"] = {"path": os.path.join(self.d, "backup"), "exists": True, "disk": "/dev/vdc",
                                "free_bytes": 100 * GB}
        B.gather = lambda a: copy.deepcopy(self.facts)
        self.calls = []
        B.mount = lambda *a: self.calls.append(("mount",) + a)
        B.run = lambda cmd, **k: self.calls.append(("run", tuple(cmd)))
        B.wait_units = lambda *a, **k: None
        B.carry_preview = lambda payload, man, *a, **k: (0, "LEFT BEHIND (0)")
        B.boot_had = lambda bdir: {}
        B.undo_boot = lambda *a: self.calls.append(("undo_boot",))
        B.do_backup = lambda *a: os.path.join(self.d, "backup", "b")
        B.containment_snapshot = lambda *a: {}
        self.unmasked = []
        B.unmask_old_side = lambda state: self.unmasked.append(list(state.get("masked", [])))
        self.payload = os.path.join(self.d, "payload")
        make_payload(self.payload)

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def masks(self, state, save=lambda: None):
        state.setdefault("masked", []).append("rime-update-check.timer")

    def start(self):
        a = B.argparse.Namespace(cmd="start", yes=True, backup=(self.facts.get("backup") or {}).get("path"),
                                 payload=self.payload, disk=[])
        with contextlib.redirect_stdout(io.StringIO()):
            return B.cmd_start(a)

    def record(self):
        with open(os.path.join(B.STATE, "state.json")) as f:
            return json.load(f)

    def fails_in(self, where):
        def boom(*a, **k):
            raise B.Failed(f"TEST failure in {where}")
        return boom

    def assert_rolled_back(self, masked):
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "rolled back", rec["steps"])
        self.assertIn("TEST failure", rec["failed"])
        self.assertEqual(self.unmasked, [masked])
        self.assertIsNone(B.record_refusal(B.start_record()))

    def test_a_failed_backup_rolls_back(self):
        B.do_backup = self.fails_in("backup")
        B.mask_old_side = self.masks
        with self.assertRaises(B.Failed):
            self.start()
        self.assert_rolled_back([])

    def test_a_rollback_after_the_relabel_commits_the_old_label_and_the_deletes(self):
        # a power cut after the record says rolled back must not bring the subvolumes or the rime-root label back
        self.facts["root"]["label"] = "apex-root"
        lsblk = B.lsblk
        self.addCleanup(setattr, B, "lsblk", lsblk)
        B.lsblk = lambda *a, **k: []
        self.to_the_boot_entry()
        B.chroot = self.fails_in("switch-to-configuration")
        with self.assertRaises(B.Failed):
            self.start()
        self.assert_rolled_back(["rime-update-check.timer"])
        cmds = [c[1] for c in self.calls if c[0] == "run"]
        top = os.path.join(B.RUN_DIR, "top")
        self.assertIn(("btrfs", "filesystem", "label", top, "rime-root"), cmds)
        back = cmds.index(("btrfs", "filesystem", "label", top, "apex-root"))
        self.assertEqual(cmds[back + 1:back + 2], [("btrfs", "filesystem", "sync", top)])
        deletes = [c for c in cmds if c[:3] == ("btrfs", "subvolume", "delete")]
        self.assertTrue(deletes)
        for c in deletes:
            self.assertEqual(c[3], "--commit-after", c)

    def test_a_failure_while_masking_unmasks_what_was_masked(self):
        def half(state, save=lambda: None):
            self.masks(state)
            raise B.Failed("TEST failure half way through the masks")
        B.mask_old_side = half
        with self.assertRaises(B.Failed):
            self.start()
        self.assert_rolled_back(["rime-update-check.timer"])

    def test_a_failed_first_fsck_gate_rolls_back(self):
        B.mask_old_side = self.masks
        B.fsck_gate = self.fails_in("fsck gate before")
        with self.assertRaises(B.Failed):
            self.start()
        self.assert_rolled_back(["rime-update-check.timer"])

    def test_every_save_of_the_record_is_atomic_and_durable(self):
        # A power cut inside start must find the old record or the new one, never half of one, and a saved step must
        # be on disk before its work begins: measured in a KVM guest, in-place writes left the record two steps behind.
        writes, synced, replaced = [], [], []
        real_open, real_fsync, real_replace = open, os.fsync, os.replace
        rec_path = os.path.join(B.STATE, "state.json")

        def spy_open(path, mode="r", *a, **k):
            if "w" in mode or "a" in mode:
                writes.append(str(path))
            return real_open(path, mode, *a, **k)

        def spy_fsync(fd):
            synced.append(fd)
            return real_fsync(fd)

        def spy_replace(src, dst):
            replaced.append((str(src), str(dst)))
            return real_replace(src, dst)
        B.open = spy_open
        B.os.fsync, B.os.replace = spy_fsync, spy_replace
        try:
            B.do_backup = self.fails_in("backup")
            B.mask_old_side = self.masks
            with self.assertRaises(B.Failed):
                self.start()
        finally:
            del B.open
            B.os.fsync, B.os.replace = real_fsync, real_replace
        self.assertNotIn(rec_path, writes, "the record was rewritten in place")
        saves = writes.count(rec_path + ".tmp")
        self.assertGreaterEqual(saves, 2, writes)   # the first step, then "rolled back"
        self.assertEqual(replaced.count((rec_path + ".tmp", rec_path)), saves)
        self.assertGreaterEqual(len(synced), 2 * saves)   # the file and its directory, every time
        self.assert_rolled_back([])

    def no_backup(self):
        del self.facts["backup"]
        self.facts["home"]["in_top_level"] = True
        B.do_backup = self.fails_in("do_backup (there is no --backup)")
        B.mask_old_side = self.masks
        B.fsck_gate = lambda *a, **k: {}

    def test_the_installed_system_is_checked_for_a_boot_mount(self):
        # The preview is not the bytes start installs (review of the first fix): after `nix-env --set`, the installed
        # toplevel's own etc/fstab is read in the target, and a /boot line there rolls the start back by name.
        self.no_backup()
        B.test_restore_point = lambda *a: {"sampled": 0}
        man = json.load(open(os.path.join(self.payload, "manifest.json")))
        chroots = []

        def chroot(t, *cmd, **kw):
            chroots.append(cmd)
            out = ""
            if cmd[:2] == (f"{man['toplevel']}/sw/bin/sh", "-c"):
                out = "/dev/disk/by-label/RIME-ESP /boot/ vfat umask=0077 0 2\n"
            return B.subprocess.CompletedProcess(cmd, 0, out, "")
        B.chroot = chroot
        B.first_activation = lambda *a, **k: self.fail("activated a system that mounts /boot from its build")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Refused) as cm:
            self.start()
        self.assertEqual(cm.exception.name, "payload-boot-from-build")
        rec = self.record()
        self.assertEqual(rec["steps"][-2:], ["install closure", "rolled back"], rec["steps"])
        self.assertIn("RIME-ESP", rec["failed"])
        sets = [i for i, c in enumerate(chroots) if "--set" in c]
        checks = [i for i, c in enumerate(chroots) if c[:2] == (f"{man['toplevel']}/sw/bin/sh", "-c")]
        self.assertEqual(len(checks), 1)
        self.assertLess(sets[0], checks[0], "the check ran before the system was installed")

    def to_the_boot_entry(self):
        """A start that gets to `switch-to-configuration boot`, with /boot a directory of the btrfs top level in this
        test's own tree (never this machine's /boot)."""
        self.no_backup()
        B.test_restore_point = lambda *a: {"sampled": 0}
        self.facts["boot"] = {**self.facts["boot"], "kind": "top-level-dir", "mounted": True}
        g = os.path.join(B.RUN_DIR, "top", "boot", "grub2")
        os.makedirs(g)
        self.old_custom = "menuentry 'Windows' {\n  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n}\n"
        pathlib.Path(g, "custom.cfg").write_text(self.old_custom)
        self.assertTrue(g.startswith(self.d))
        B.undo_boot = self.saved["undo_boot"]   # the real rollback of the boot side, on this test's tree
        B.first_activation = lambda *a, **k: B.subprocess.CompletedProcess(a, 0, "", "")
        self.armed = []
        B.loader_esp = lambda: {"name": "/dev/vda1", "partuuid": "11111111-2222-3333-4444-555555555555"}
        B.boot_env_set = lambda dev, values: self.armed.append((dev["name"], dict(values))) or values
        return g

    def test_start_arms_the_fallback_before_its_commit_point(self):
        g = self.to_the_boot_entry()
        seen = {}

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                # the commit point: by now GRUB's count is armed and custom.cfg holds the blocks around the include
                seen["armed"] = list(self.armed)
                seen["custom"] = pathlib.Path(g, "custom.cfg").read_text()
                seen["record"] = self.record()
                raise B.Failed("TEST stop at switch-to-configuration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with self.assertRaises(B.Failed):
            self.start()
        self.assertEqual(seen["armed"], [("/dev/vda1", {B.MOVE_VAR: "armed", "rime_boot_ok": "0"})])
        self.assertEqual(seen["custom"], self.old_custom + B.FALLBACK_BLOCK + B.INCLUDE_BLOCK + B.FALLBACK_APPLY_BLOCK)
        self.assertEqual(seen["record"]["fallback"], "armed")
        self.assertEqual(seen["record"]["steps"][-2:], ["arm the fallback", "first activation and boot entry"])
        # the start's own rollback puts custom.cfg back as it was
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)
        self.assertEqual(self.record()["steps"][-1], "rolled back")

    def test_a_read_only_boot_is_writable_for_the_start_and_put_back(self):
        # bootc's fstab line mounts a /boot partition `ro` (encrypted v3.2.2 installs, 2026-12-30): the start installed
        # everything, could not write custom.cfg, and its rollback failed the same way
        g = self.to_the_boot_entry()
        boot = ReadOnlyBoot(os.path.dirname(g), self.calls)
        seen = []

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                seen.append((boot.ro, B.FALLBACK_BLOCK in pathlib.Path(g, "custom.cfg").read_text()))
                raise B.Failed("TEST failure at switch-to-configuration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with boot, self.assertRaisesRegex(B.Failed, "TEST failure"):
            self.start()
        self.assertEqual(seen, [(False, True)])
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)
        self.assert_rolled_back(["rime-update-check.timer"])
        self.assertTrue(boot.ro, "/boot was left writable")
        bind = next(i for i, c in enumerate(self.calls) if c[:2] == ("mount", "--bind") and c[2] == boot.bdir)
        self.assertLess(self.calls.index(("run", tuple(boot.RW))), bind,
                        "/boot was bound into the new system while it was read-only")

    def test_a_boot_made_read_only_again_during_the_start_is_remounted(self):
        g = self.to_the_boot_entry()
        boot = ReadOnlyBoot(os.path.dirname(g), self.calls)
        reached = []

        def chroot(t, *cmd, **kw):
            if "validate" in cmd:
                boot.ro = True   # another program put the shared filesystem flag back
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                reached.append(True)
                raise B.Failed("TEST failure at switch-to-configuration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with boot, self.assertRaisesRegex(B.Failed, "TEST failure"):
            self.start()
        self.assertEqual(reached, [True])
        self.assert_rolled_back(["rime-update-check.timer"])

    def test_a_boot_made_read_only_after_its_last_write_is_still_rolled_back(self):
        g = self.to_the_boot_entry()
        boot = ReadOnlyBoot(os.path.dirname(g), self.calls)

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                boot.ro = True
                raise B.Failed("TEST failure at switch-to-configuration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with boot, self.assertRaisesRegex(B.Failed, "TEST failure"):
            self.start()
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)
        self.assert_rolled_back(["rime-update-check.timer"])
        self.assertTrue(boot.ro, "/boot was left writable")

    def test_a_boot_that_cannot_be_made_writable_stops_the_start_before_anything_is_made(self):
        g = self.to_the_boot_entry()
        boot = ReadOnlyBoot(os.path.dirname(g), self.calls, stuck=True)
        with boot, self.assertRaisesRegex(B.Failed, "could not be remounted read-write"):
            self.start()
        rec = self.record()
        self.assertEqual(rec["steps"], ["rolled back"])
        self.assertIsNone(B.record_refusal(B.start_record()), "rime update is refused after a start that did nothing")
        self.assertEqual([c for c in self.calls if c[0] == "run" and "subvolume" in c[1]], [])

    def test_a_writable_boot_is_not_remounted(self):
        self.to_the_boot_entry()
        B.chroot = self.fails_in("chroot")
        with self.assertRaises(B.Failed):
            self.start()
        self.assertEqual([c for c in self.calls if "remount" in " ".join(map(str, c[1])) and c[0] == "run"], [])

    def test_a_payload_swapped_after_verify_is_not_what_start_installs(self):
        # H1 (2026-12-16): the store and the registration are installed from the descriptors verify_payload hashed.
        # Swapped on disk after the check (here: in the window carry_preview runs in), what reaches tar and nix-store
        # is still the verified bytes.
        self.to_the_boot_entry()
        evil = os.path.join(self.d, "evil")
        os.makedirs(evil)

        def swap(payload, man, *a, **k):
            for n, data in (("store.tar.zst", b"EVIL store"), ("registration", b"EVIL reg")):
                pathlib.Path(evil, n).write_bytes(data)
                os.replace(os.path.join(evil, n), os.path.join(self.payload, n))
            return 0, "LEFT BEHIND (0)"
        B.carry_preview = swap
        got = {}

        def drain(fd):
            out = b""
            while True:
                b = os.read(fd, 1 << 16)
                if not b:
                    return out
                out += b

        def run(cmd, **k):
            self.calls.append(("run", tuple(cmd)))
            if cmd[:1] == ["tar"]:
                got["tar"] = (tuple(cmd), drain(k["stdin"]))

        def chroot(t, *cmd, stdin=None, **kw):
            if "--load-db" in cmd:
                got["registration"] = drain(stdin)
                raise B.Failed("TEST stop after the registration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.run, B.chroot = run, chroot
        with self.assertRaises(B.Failed):
            self.start()
        self.assertEqual(got["tar"][1], b"store")
        self.assertIn("-", got["tar"][0])
        self.assertNotIn(os.path.join(self.payload, "store.tar.zst"), got["tar"][0])
        self.assertEqual(got["registration"], b"reg")

    def test_an_unsigned_payload_kernel_rolls_back_before_boot_is_written(self):
        g = self.to_the_boot_entry()

        def refuse(p, cert=None):
            self.verified.append(p)
            raise B.Refused("payload-kernel-signature", "TEST not signed by the Rime MOK")
        B.verify_secureboot = refuse
        B.chroot = lambda t, *cmd, **kw: (self.fail("switch-to-configuration ran with an unsigned kernel")
                                          if cmd and cmd[0].endswith("/bin/switch-to-configuration")
                                          else B.subprocess.CompletedProcess(cmd, 0, "", ""))
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Refused) as e:
            self.start()
        self.assertEqual(e.exception.name, "payload-kernel-signature")
        self.assertEqual(len(self.verified), 1)
        self.assertTrue(self.verified[0].endswith("/kernel") or "/nix/store/" in self.verified[0], self.verified)
        self.assertEqual(self.record()["steps"][-2:], ["install closure", "rolled back"])
        self.assertEqual(self.armed, [])
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)

    def test_a_menu_kernel_that_fails_the_check_rolls_the_boot_entry_back(self):
        g = self.to_the_boot_entry()
        calls = []

        def second_refuses(p, cert=None):
            calls.append(p)
            if len(calls) > 1:
                raise B.Refused("payload-kernel-signature", "TEST the menu's kernel is not signed")
            return {"path": p, "sha256": "0" * 64, "signature": 0}
        B.verify_secureboot = second_refuses

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                pathlib.Path(g, "rime-nixos.cfg").write_text("menuentry 'Rime' {\n  linux /boot/rime/nixos/k\n}\n")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Refused):
            self.start()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], os.path.join(B.RUN_DIR, "top", "boot", "rime/nixos/k-bzImage.efi"))
        self.assertEqual(self.record()["steps"][-2:], ["first activation and boot entry", "rolled back"])
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)

    def test_a_rollback_that_leaves_a_subvolume_does_not_say_rolled_back(self):
        # M4: the deletes are checked; a subvolume still there leaves the record unfinished for recover to finish
        self.to_the_boot_entry()
        top = os.path.join(B.RUN_DIR, "top")
        os.makedirs(os.path.join(top, "@nix"), exist_ok=True)       # the delete below "fails": it stays
        B.chroot = lambda t, *cmd, **kw: (_ for _ in ()).throw(B.Failed("TEST stop at switch-to-configuration")) \
            if cmd and cmd[0].endswith("/bin/switch-to-configuration") else B.subprocess.CompletedProcess(cmd, 0, "", "")
        with self.assertRaises(B.Failed) as e:
            self.start()
        self.assertIn("could not delete @nix", str(e.exception))
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "rollback incomplete")
        self.assertEqual(rec["rollback_left"], ["@nix"])
        self.assertEqual(B.record_refusal(rec)[0], "start-unfinished")
        os.rmdir(os.path.join(top, "@nix"))

    def test_a_stop_signal_before_the_commit_point_rolls_back(self):
        # M7: the unit is stopped (SIGTERM) while the closure installs: the start rolls back like any failure, and a
        # second signal during the rollback does not stop it halfway
        B.mask_old_side = self.masks

        def stopped(*a, **k):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.5)   # the handler runs here, on the next bytecode
            self.fail("SIGTERM did not stop the start")
        B.fsck_gate = stopped
        undo = B.undo_boot

        def undo_again(*a):
            os.kill(os.getpid(), signal.SIGHUP)   # during the rollback: noted, not obeyed
            return undo(*a)
        B.undo_boot = undo_again
        before = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(B.Interrupted):
            self.start()
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "rolled back", rec["steps"])
        self.assertIn("SIGTERM", rec["failed"])
        self.assertEqual(self.unmasked, [["rime-update-check.timer"]])
        self.assertEqual(self.inhibitors, ["taken", "released"])
        self.assertIs(signal.getsignal(signal.SIGTERM), before, "the handler outlived the start")

    def test_a_stop_signal_during_the_rollback_of_a_failure_is_noted_not_obeyed(self):
        B.mask_old_side = self.masks
        B.fsck_gate = self.fails_in("fsck gate before")
        undo = B.undo_boot

        def undo_signalled(*a):
            os.kill(os.getpid(), signal.SIGTERM)
            return undo(*a)
        B.undo_boot = undo_signalled
        with self.assertRaises(B.Failed):
            self.start()
        self.assertEqual(self.record()["steps"][-1], "rolled back")
        self.assertEqual(self.unmasked, [["rime-update-check.timer"]])

    def test_a_stop_signal_after_the_commit_point_lets_the_start_finish(self):
        # M7: from switch-to-configuration on, a signal is noted and the start completes; the move stands
        self.to_the_boot_entry()

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                os.kill(os.getpid(), signal.SIGTERM)
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        rc = self.start()
        self.assertEqual(rc, B.EXIT_OK)
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "done", rec["steps"])
        self.assertEqual(rec["signals_after_commit"], ["SIGTERM"])
        self.assertEqual(self.inhibitors, ["taken", "released"], "the lock outlived the start")

    def test_a_terminal_that_goes_away_costs_the_output_not_the_start(self):
        # M7: systemd-run --pipe hands the unit the terminal; closed mid-start, every write fails. The start goes on.
        self.to_the_boot_entry()
        B.chroot = lambda t, *cmd, **kw: B.subprocess.CompletedProcess(cmd, 0, "", "")

        class Gone(io.StringIO):
            def write(self, text):
                raise OSError(errno.EIO, "terminal gone")
        a = B.argparse.Namespace(cmd="start", yes=True, backup=None, payload=self.payload, disk=[])
        with contextlib.redirect_stdout(Gone()), contextlib.redirect_stderr(Gone()):
            rc = B.cmd_start(a)
        self.assertEqual(rc, B.EXIT_OK)
        self.assertEqual(self.record()["steps"][-1], "done")

    def test_the_inhibitor_is_taken_before_anything_is_written(self):
        def refused():
            self.assertFalse(os.path.exists(B.STATE), "the record was written before the inhibitor was held")
            raise B.Refused("no-inhibitor", "TEST")
        B.take_inhibitor = refused
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Refused) as e:
            B.cmd_start(B.argparse.Namespace(cmd="start", yes=True, backup=None, payload=self.payload, disk=[]))
        self.assertEqual(e.exception.name, "no-inhibitor")
        self.assertEqual(self.calls, [])

    def test_everything_is_on_disk_before_the_commit_point(self):
        # M2: a cut right after the menu file must find the first activation's writes, host.toml and the rest durable
        g = self.to_the_boot_entry()
        top = os.path.join(B.RUN_DIR, "top")
        mark = {}
        B.first_activation = lambda *a, **k: mark.setdefault("at", len(self.calls)) and None or \
            B.subprocess.CompletedProcess(a, 0, "", "")
        seen = {}

        def chroot(t, *cmd, **kw):
            if cmd and cmd[0].endswith("/bin/switch-to-configuration"):
                seen["after_activation"] = self.calls[mark["at"]:]
                raise B.Failed("TEST stop at switch-to-configuration")
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.chroot = chroot
        with self.assertRaises(B.Failed):
            self.start()
        self.assertIn(("run", ("btrfs", "filesystem", "sync", top)), seen["after_activation"])
        self.assertTrue(os.path.isdir(g))

    def test_a_loader_that_names_no_esp_rolls_back_before_the_commit_point(self):
        g = self.to_the_boot_entry()
        B.loader_esp = lambda: None
        B.chroot = lambda t, *cmd, **kw: (self.fail("switch-to-configuration ran without a fallback")
                                          if cmd and cmd[0].endswith("/bin/switch-to-configuration")
                                          else B.subprocess.CompletedProcess(cmd, 0, "", ""))
        with self.assertRaises(B.Failed) as e:
            self.start()
        self.assertIn("fallback cannot be armed", str(e.exception))
        self.assertEqual(self.armed, [])
        self.assertEqual(pathlib.Path(g, "custom.cfg").read_text(), self.old_custom)
        self.assertEqual(self.record()["steps"][-2:], ["arm the fallback", "rolled back"])

    def test_start_without_backup_tests_the_snapshot_as_its_restore_point(self):
        # No drive: start goes on with no backup step; the read-only @pre-nixos snapshot is restore-tested right after
        # it is taken, and a failed restore test removes it and rolls back like any other failure.
        self.no_backup()
        tested = []

        def restore_test(snap, var_fsroot, live_home):
            tested.append((snap, var_fsroot, live_home))
            raise B.Failed("TEST failure in the restore test")
        B.test_restore_point = restore_test
        with self.assertRaises(B.Failed):
            self.start()
        self.assert_rolled_back(["rime-update-check.timer"])
        rec = self.record()
        self.assertEqual(rec["steps"][0], "old side", rec["steps"])
        self.assertNotIn("backup", rec["steps"])
        self.assertIsNone(rec["backup"])
        top = os.path.join(B.RUN_DIR, "top")
        self.assertEqual(tested, [(os.path.join(top, "@pre-nixos"), self.facts["var_fsroot"],
                                   os.path.join(top, self.facts["var_fsroot"].lstrip("/"), "home"))])
        cmds = [c[1] for c in self.calls if c[0] == "run"]
        snap = ("btrfs", "subvolume", "snapshot", "-r", top, os.path.join(top, "@pre-nixos"))
        self.assertIn(snap, cmds)
        self.assertIn(("btrfs", "subvolume", "delete", "--commit-after", os.path.join(top, "@pre-nixos")), cmds)
        self.assertLess(cmds.index(snap), len(cmds) - 1)

    def test_start_carries_the_flatpak_apps_in_the_carry_step(self):
        # The old /var/lib/flatpak (in the btrfs top level, beside the old home) is copied into the target's
        # /var/lib/flatpak during "carry /etc", after the closure is installed, and the record says so.
        self.no_backup()
        B.test_restore_point = lambda *a: {"sampled": 0}
        B.chroot = lambda t, *cmd, **kw: B.subprocess.CompletedProcess(cmd, 0, "", "")
        top = os.path.join(B.RUN_DIR, "top")
        old = os.path.join(top, self.facts["var_fsroot"].lstrip("/"), B.FLATPAK_REL)
        os.makedirs(os.path.join(old, "repo"))
        saved = B.boot_table
        B.boot_table = self.fails_in("the boot table, right after the carry")
        try:
            with self.assertRaises(B.Failed):
                self.start()
        finally:
            B.boot_table = saved
        rec = self.record()
        self.assertEqual(rec["steps"][-2:], ["carry /etc (rime-hostlayer)", "rolled back"], rec["steps"])
        self.assertEqual(rec["flatpak_carried"], "carried")
        cp = ("cp", "-a", "--reflink=always", "--one-file-system", old + "/.",
              os.path.join(B.RUN_DIR, "target", "var", B.FLATPAK_REL))
        cmds = [c[1] for c in self.calls if c[0] == "run"]
        self.assertIn(cp, cmds)

    def test_start_carries_var_data_and_leaves_its_report_readable(self):
        # D1-D4: in the same step, the old /var's data trees are copied and the rest named; the report is printed in
        # the move's own output and left on the new system for everyone to read (names only, 0644)
        self.no_backup()
        B.test_restore_point = lambda *a: {"sampled": 0}
        B.chroot = lambda t, *cmd, **kw: B.subprocess.CompletedProcess(cmd, 0, "", "")
        top = os.path.join(B.RUN_DIR, "top")
        old = os.path.join(top, self.facts["var_fsroot"].lstrip("/"))
        os.makedirs(os.path.join(old, "lib/libvirt/images"))
        os.makedirs(os.path.join(old, "lib/docker"))
        pathlib.Path(old, "lib/docker/x").write_text("x")
        saved = B.boot_table
        B.boot_table = self.fails_in("the boot table, right after the carry")
        out = io.StringIO()
        a = B.argparse.Namespace(cmd="start", yes=True, backup=None, payload=self.payload, disk=[])
        try:
            with contextlib.redirect_stdout(out), self.assertRaises(B.Failed):
                B.cmd_start(a)
        finally:
            B.boot_table = saved
        rec = self.record()
        self.assertEqual(rec["var_carried"]["carried"]["lib/libvirt"], "carried")
        self.assertEqual(rec["var_carried"]["left_behind"], ["/var/lib/docker"])
        cmds = [c[1] for c in self.calls if c[0] == "run"]
        self.assertIn(("cp", "-a", "--reflink=always", "--one-file-system", os.path.join(old, "lib/libvirt"),
                       os.path.join(B.RUN_DIR, "target", "var", "lib/libvirt")), cmds)
        rp = os.path.join(B.RUN_DIR, "target", "var", B.VAR_REPORT_REL)
        self.assertEqual(stat.S_IMODE(os.stat(rp).st_mode), 0o644)
        self.assertIn("/var/lib/docker", pathlib.Path(rp).read_text())
        self.assertIn("/var/lib/docker", out.getvalue())

    def test_start_without_backup_refuses_a_home_subvolume(self):
        self.no_backup()
        self.facts["home"]["in_top_level"] = False
        before = self.calls[:]
        self.assertEqual(self.start(), B.EXIT_REFUSED)
        self.assertEqual(self.calls, before, "start touched the machine")
        self.assertIsNone(B.start_record())

    def write_record(self, rec):
        os.makedirs(B.STATE, exist_ok=True)
        with open(os.path.join(B.STATE, "state.json"), "w") as f:
            f.write(rec if isinstance(rec, str) else json.dumps(rec))

    def check(self):
        a = B.argparse.Namespace(cmd="check", explain=True, json=False, backup=None, disk=[], payload=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_check(a)
        return rc, out.getvalue()

    def test_check_and_start_refuse_over_an_unfinished_start(self):
        rc, out = self.check()
        self.assertEqual(rc, B.EXIT_OK, out)  # positive control: no record
        for rec, name in (({"steps": ["backup", "old side"]}, "start-unfinished"),
                          ({"steps": ["backup", "done"], "done": "2026-11-03"}, "already-moved"),
                          ("{not json", "start-record-unreadable")):
            self.write_record(rec)
            rc, out = self.check()
            self.assertEqual(rc, B.EXIT_REFUSED, out)
            self.assertIn(name, out)
            B.mask_old_side = self.masks
            before = self.calls[:]
            self.assertEqual(self.start(), B.EXIT_REFUSED)
            self.assertEqual(self.calls, before, "start touched the machine over an existing record")

    def test_a_start_that_rolled_back_allows_another(self):
        self.write_record({"steps": ["backup", "rolled back"], "failed": "TEST"})
        rc, out = self.check()
        self.assertEqual(rc, B.EXIT_OK, out)

    def test_a_start_interrupted_by_ctrl_c_rolls_back_and_allows_another(self):
        # topology-e: Ctrl-C on the console during the closure install. KeyboardInterrupt is a BaseException, so the
        # rollback runs; str(KeyboardInterrupt()) is "", so `failed` used to be "", and check/start then refused
        # start-unfinished over a start that HAD rolled back, while `rime` (key present) allowed every bootc verb.
        B.mask_old_side = self.masks

        def interrupted(*a, **k):
            raise KeyboardInterrupt
        B.fsck_gate = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.start()
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "rolled back", rec["steps"])
        self.assertEqual(rec["failed"], "KeyboardInterrupt")
        self.assertEqual(self.unmasked, [["rime-update-check.timer"]])
        self.assertIsNone(B.record_refusal(B.start_record()))
        rc, out = self.check()
        self.assertEqual(rc, B.EXIT_OK, out)

    def test_the_record_rule_is_the_readiness_release_rule(self):
        # The same table as rimed/rime/src/nixos_bridge.rs `classify` and rime-update-check's predicate (readiness
        # release): `failed` PRESENT (any value) with "rolled back" last allows; `done` set (not null) wins over
        # everything; steps that are not a list name no step.
        allow = ({"steps": ["backup", "rolled back"], "failed": ""},       # a record #137's bridge wrote on Ctrl-C
                 {"steps": ["backup", "rolled back"], "failed": None},
                 {"steps": ["rolled back"], "failed": "x", "done": None})
        for rec in allow:
            self.assertIsNone(B.record_refusal(rec), rec)
        refuse = (({"steps": ["backup", "rolled back"], "failed": "x", "done": "D"}, "already-moved"),
                  ({"steps": ["done"], "done": ""}, "already-moved"),
                  ({"steps": ["backup", "rolled back"]}, "start-unfinished"),
                  ({"steps": ["backup", "old side"], "failed": "x"}, "start-unfinished"),
                  ({"steps": {"rolled back": 1}, "failed": "x"}, "start-unfinished"),
                  ({"steps": "rolled back", "failed": "x"}, "start-unfinished"),
                  ({}, "start-unfinished"))
        for rec, name in refuse:
            got = B.record_refusal(rec)
            self.assertIsNotNone(got, rec)
            self.assertEqual(got[0], name, rec)


class NoCowHome(unittest.TestCase):
    """start makes the No_COW (chattr +C) entries of the old home in @home first (prepare_nocow): btrfs refuses to clone
    between files whose No_COW flags differ, and the first real move of katana stopped at the home copy on its Steam
    library (2026-12-21). The flags are faked here; the real ioctls are exercised on btrfs by hand."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.src, self.dst = os.path.join(self.d, "home"), os.path.join(self.d, "new")
        for p in ("u/steam/apps", "u/avd", "u/plain", "u/steam/cowdir"):
            os.makedirs(os.path.join(self.src, p))
        os.makedirs(self.dst)
        for p in ("u/steam/apps/game.bin", "u/steam/cow.txt", "u/avd/snap.pb", "u/avd/cfg.ini", "u/plain/a.txt"):
            pathlib.Path(self.src, p).write_text("x")
        os.link(os.path.join(self.src, "u/avd/snap.pb"), os.path.join(self.src, "u/plain/snap-link.pb"))
        self.nocow = {os.path.join(self.src, p)
                      for p in ("u/steam", "u/steam/apps", "u/steam/apps/game.bin", "u/avd/snap.pb", "u/plain/snap-link.pb")}
        self.set = {}

    def tearDown(self):
        shutil.rmtree(self.d)

    def flags(self, p):
        return B.FS_NOCOW_FL if p in self.nocow else 0

    def setflag(self, p, on):
        self.set[os.path.relpath(p, self.dst)] = on

    def test_only_entries_that_would_inherit_the_wrong_flag_are_made(self):
        n = B.prepare_nocow(self.src, self.dst, self.flags, self.setflag)
        # u/steam is No_COW under a COW home and its COW children are the exceptions; u/steam/apps inherits; the lone
        # No_COW file is made once though it has two names (cp links the second).
        made = set(self.set)
        self.assertEqual(n, 4)
        self.assertEqual({k: v for k, v in self.set.items() if not k.endswith(".pb")},
                         {"u/steam": True, "u/steam/cow.txt": False, "u/steam/cowdir": False})
        self.assertEqual(len(made & {"u/avd/snap.pb", "u/plain/snap-link.pb"}), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "u/steam/cowdir")))
        self.assertFalse(os.path.exists(os.path.join(self.dst, "u/steam/apps")))
        for k in made:
            if k.endswith(".pb"):
                self.assertEqual(os.path.getsize(os.path.join(self.dst, k)), 0)

    def test_a_home_without_no_cow_is_left_alone(self):
        self.nocow = set()
        self.assertEqual(B.prepare_nocow(self.src, self.dst, self.flags, self.setflag), 0)
        self.assertEqual(os.listdir(self.dst), [])

    def test_a_no_cow_target_gets_the_cow_entries(self):
        self.nocow.add(self.dst)
        B.prepare_nocow(self.src, self.dst, self.flags, self.setflag)
        self.assertIs(self.set["u"], False)
        self.assertIs(self.set["u/steam"], True)
        self.assertNotIn("u/avd", self.set)

    def test_symlinks_and_other_files_are_skipped(self):
        os.symlink("/etc", os.path.join(self.src, "u/steam/link"))
        os.mkfifo(os.path.join(self.src, "u/steam/fifo"))
        B.prepare_nocow(self.src, self.dst, self.flags, self.setflag)
        self.assertFalse(os.path.lexists(os.path.join(self.dst, "u/steam/link")))
        self.assertFalse(os.path.lexists(os.path.join(self.dst, "u/steam/fifo")))

    def test_a_missing_source_makes_nothing(self):
        self.assertEqual(B.prepare_nocow(os.path.join(self.d, "gone"), self.dst, self.flags, self.setflag), 0)

    def test_start_and_flatpak_prepare_before_the_copy(self):
        src = pathlib.Path(PROG).read_text()
        self.assertLess(src.index('n = prepare_nocow(src_home, os.path.join(top, "@home"))'),
                        src.index('"--one-file-system", src_home + "/."'))
        self.assertLess(src.index("        prepare_nocow(src, dst)\n"),
                        src.index('"--one-file-system", src + "/.", dst]'))


class FlatpakCarry(unittest.TestCase):
    """start reflink-copies the old /var/lib/flatpak into the new system (carry_flatpak): the system Flatpaks and their
    launchers were gone after the first real move (L16, 2026-11-13). A failed copy is removed, the move goes on.
    Mutants flatpak-not-carried, flatpak-copy-kept-on-failure, flatpak-reflink-auto (nix/tests/bridge.nix)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved_run = B.run
        self.src = os.path.join(self.d, "old/var/lib/flatpak")
        self.dst = os.path.join(self.d, "new/var/lib/flatpak")
        os.makedirs(os.path.join(self.src, "exports/share/applications"))
        pathlib.Path(self.src, "exports/share/applications/app.zen_browser.zen.desktop").write_text(
            "[Desktop Entry]\nExec=/usr/bin/flatpak run app.zen_browser.zen\n")
        pathlib.Path(self.src, ".rime-flathub-added").touch()
        self.cmds = []

    def tearDown(self):
        B.run = self.saved_run
        shutil.rmtree(self.d)

    def copying_run(self, cmd, **k):
        self.cmds.append(list(cmd))
        shutil.copytree(cmd[-2].rstrip(".").rstrip("/"), cmd[-1], symlinks=True, dirs_exist_ok=True)

    def test_copied_by_reflink_into_the_new_system(self):
        B.run = self.copying_run
        self.assertEqual(B.carry_flatpak(self.src, self.dst), "carried")
        self.assertEqual(self.cmds, [["cp", "-a", "--reflink=always", "--one-file-system", self.src + "/.", self.dst]])
        self.assertTrue(os.path.isfile(os.path.join(self.dst, "exports/share/applications/app.zen_browser.zen.desktop")))
        self.assertTrue(os.path.exists(os.path.join(self.dst, ".rime-flathub-added")))

    def test_an_empty_target_is_used(self):
        os.makedirs(self.dst)
        B.run = self.copying_run
        self.assertEqual(B.carry_flatpak(self.src, self.dst), "carried")

    def test_a_failed_copy_is_removed_and_the_move_goes_on(self):
        def half(cmd, **k):
            os.makedirs(os.path.join(cmd[-1], "repo/objects"), exist_ok=True)
            raise B.Failed("cp exited 1: No space left on device")
        B.run = half
        got = B.carry_flatpak(self.src, self.dst)
        self.assertTrue(got.startswith("not carried: "), got)
        self.assertIn("No space left", got)
        self.assertFalse(os.path.lexists(self.dst), "a half-copied repository was left in the new system")

    def test_a_target_with_content_is_left_alone(self):
        os.makedirs(self.dst)
        pathlib.Path(self.dst, "keep").write_text("x")
        B.run = lambda *a, **k: self.fail("copied over an existing installation")
        got = B.carry_flatpak(self.src, self.dst)
        self.assertTrue(got.startswith("not carried: "), got)
        self.assertEqual(os.listdir(self.dst), ["keep"])

    def test_none_on_the_old_system(self):
        shutil.rmtree(self.src)
        B.run = lambda *a, **k: self.fail("ran a copy of nothing")
        self.assertEqual(B.carry_flatpak(self.src, self.dst), "none on the old system")
        self.assertFalse(os.path.lexists(self.dst))



class VarCarry(unittest.TestCase):
    """D1-D4: the owner's data in the old /var (rootful podman, libvirt, rime-secretd, fingerprints, `rime backup`
    keys) is reflink-copied into the new system; every other entry of the old /var/lib is named in the report as left
    behind or as the old system's bookkeeping, and the `rime install` list is named, never copied."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved = {n: getattr(B, n) for n in ("run", "nested_mounts")}
        self.old, self.new = os.path.join(self.d, "old/var"), os.path.join(self.d, "new/var")
        for rel, f in (("lib/containers/storage/overlay", "layer"), ("lib/libvirt/images", "vm.qcow2"),
                       ("lib/rime-secretd", "store"), ("lib/fprint/alex", "print"), ("lib/rime-backup", "key"),
                       ("lib/docker", "x"), ("lib/tailscale", "state"), ("lib/AccountsService/icons", "alex"),
                       ("lib/dnf", "history"), ("lib/flatpak/app", "x"), ("lib/bluetooth/70:1A", "settings"),
                       ("lib/rime/channel", "edge"), ("lib/rime/lid", "x"), ("lib/rime/nixos-bridge", "state.json"),
                       ("lib/rime/pkg", "state.json"), ("lib/rime/secureboot-key", "stamp")):
            os.makedirs(os.path.join(self.old, rel), exist_ok=True)
            pathlib.Path(self.old, rel, f).write_text(rel)
        os.makedirs(os.path.join(self.old, "lib/empty"))
        os.chmod(os.path.join(self.old, "lib/rime-secretd"), 0o700)
        pathlib.Path(self.old, "lib/rime/pkg/requested").write_text("# requested\nhtop\ndeb:some-tool\n\n")
        os.makedirs(self.new)
        self.cmds = []
        B.run = self.copying_run
        B.nested_mounts = lambda p: []

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def copying_run(self, cmd, **k):
        self.cmds.append(list(cmd))
        shutil.copytree(cmd[-2], cmd[-1], symlinks=True)
        shutil.copystat(cmd[-2], cmd[-1])

    def test_every_data_tree_is_carried_and_everything_else_is_named(self):
        r = B.carry_var(self.old, self.new)
        self.assertEqual(r["carried"], {rel: "carried" for rel, _ in B.VAR_CARRY})
        for rel, _ in B.VAR_CARRY:
            self.assertIn(["cp", "-a", "--reflink=always", "--one-file-system", os.path.join(self.old, rel),
                           os.path.join(self.new, rel)], self.cmds)
        self.assertTrue(os.path.isfile(os.path.join(self.new, "lib/libvirt/images/vm.qcow2")))
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.new, "lib/rime-secretd")).st_mode), 0o700)
        self.assertEqual(r["left_behind"], ["/var/lib/AccountsService", "/var/lib/docker", "/var/lib/rime/channel",
                                            "/var/lib/rime/lid", "/var/lib/tailscale"])
        self.assertEqual(r["old_system"], ["/var/lib/dnf"])
        self.assertEqual(r["packages"], ["htop", "deb:some-tool"])
        text = B.var_report(r)
        for line in ("/var/lib/docker", "/var/lib/rime/channel", "htop", "deb:some-tool", "rime migrate finish",
                     "/var/lib/libvirt (libvirt virtual machines and their disk images): carried",
                     "/var/lib/bluetooth: pairings carried by rime-hostlayer", "dnf"):
            self.assertIn(line, text)

    CATALOGUE = {
        "aliases": {"obs": "obs-studio", "qemu-kvm": "qemu"},
        "features": {"gaming": {"offered": True, "switch": "/var/lib/rime/switch/rime-feature@gaming.target.on"},
                     "virtualization": {"offered": True,
                                        "switch": "/var/lib/rime/switch/rime-feature@virtualization.target.on"},
                     "anticheat": {"offered": False, "switch": "/var/lib/rime/switch/rime-feature@anticheat.target.on"}},
        "entries": {"steam": {"kind": "toggle", "feature": "gaming"},
                    "gamescope": {"kind": "toggle", "feature": "gaming"},
                    "qemu": {"kind": "toggle", "feature": "virtualization"},
                    "ac-kernel": {"kind": "toggle", "feature": "anticheat"},
                    "obs-studio": {"kind": "flatpak", "id": "com.obsproject.Studio"},
                    "wine": {"kind": "nix", "attrs": ["wine"]},
                    "helium": {"kind": "refuse", "reason": "Helium is in neither nixpkgs nor Flathub"}},
    }

    def test_rime_install_names_become_features_and_one_install_line(self):
        # katana (2026-12-22): steam came over as a name in a report, and Gaming Mode was missing until someone typed
        # `rime install steam` and updated again.
        plan = B.package_plan(["steam", "gamescope", "qemu-kvm", "obs", "obs-studio", "wine", "helium", "ac-kernel",
                               "blender-nightly"], self.CATALOGUE)
        self.assertEqual(sorted(plan["features"]), ["gaming", "virtualization"])
        self.assertEqual(plan["features"]["gaming"]["names"], ["steam", "gamescope"])
        self.assertEqual(plan["install"], ["obs-studio", "wine"])
        self.assertEqual(plan["none"], ["helium: Helium is in neither nixpkgs nor Flathub",
                                        "ac-kernel: not installable on NixOS", "blender-nightly: not in Rime's catalogue"])
        t = os.path.join(self.d, "target")
        B.switch_features(t, plan)
        self.assertTrue(os.path.isfile(os.path.join(t, "var/lib/rime/switch/rime-feature@gaming.target.on")))
        self.assertTrue(os.path.isfile(os.path.join(t, "var/lib/rime/switch/rime-feature@virtualization.target.on")))
        self.assertFalse(os.path.exists(os.path.join(t, "var/lib/rime/switch/rime-feature@anticheat.target.on")))
        r = B.carry_var(self.old, self.new)
        r["package_plan"] = plan
        text = B.var_report(r)
        self.assertIn("switched on: the gaming system (steam, gamescope)", text)
        self.assertIn("install them again: sudo rime update && sudo rime install obs-studio wine", text)
        self.assertIn("not available: blender-nightly", text)

    def test_no_catalogue_names_every_package_as_unknown(self):
        plan = B.package_plan(["steam"], {})
        self.assertEqual(plan, {"features": {}, "install": [], "none": ["steam: not in Rime's catalogue"]})

    def test_a_tree_with_subvolumes_inside_is_not_copied_in_part(self):
        nested = os.path.join(self.old, "lib/containers/storage/btrfs/subvolumes/abc")
        B.nested_mounts = lambda p: [nested] if p.endswith("lib/containers") else []
        r = B.carry_var(self.old, self.new)
        self.assertIn("not carried: it holds other btrfs subvolumes", r["carried"]["lib/containers"])
        self.assertFalse(os.path.exists(os.path.join(self.new, "lib/containers")))
        self.assertEqual(r["carried"]["lib/libvirt"], "carried")

    def test_nested_mounts_names_a_directory_on_another_device(self):
        B.nested_mounts = self.saved["nested_mounts"]
        top = os.path.join(self.old, "lib/containers")
        self.assertEqual(B.nested_mounts(top), [])
        sub = os.path.join(top, "storage/overlay")
        real = os.lstat

        class St:
            def __init__(self, st):
                self.st_mode, self.st_dev = st.st_mode, st.st_dev + 1

        try:
            os.lstat = lambda p, *a, **k: St(real(p)) if p == sub else real(p, *a, **k)
            self.assertEqual(B.nested_mounts(top), [sub])
        finally:
            os.lstat = real

    def test_a_failed_copy_is_removed_and_said(self):
        def failing(cmd, **k):
            os.makedirs(cmd[-1])
            pathlib.Path(cmd[-1], "half").write_text("x")
            raise B.subprocess.CalledProcessError(1, cmd)
        B.run = failing
        r = B.carry_var(self.old, self.new)
        self.assertTrue(all(v.startswith("not carried:") for v in r["carried"].values()), r["carried"])
        # the parent a nested tree is copied into (lib/rime) may stay, empty; no half copy does
        left = [os.path.join(d, n) for d, _, fs in os.walk(os.path.join(self.new, "lib")) for n in fs]
        self.assertEqual(left, [])
        self.assertEqual(sorted(os.listdir(os.path.join(self.new, "lib"))), ["rime"])
        self.assertEqual(os.listdir(os.path.join(self.new, "lib/rime")), [])

    def test_an_existing_tree_on_the_new_system_is_not_overwritten(self):
        os.makedirs(os.path.join(self.new, "lib/libvirt"))
        pathlib.Path(self.new, "lib/libvirt/nixos-own").write_text("x")
        os.makedirs(os.path.join(self.new, "lib/fprint"))   # empty: replaced by the old one
        r = B.carry_var(self.old, self.new)
        self.assertIn("already exists", r["carried"]["lib/libvirt"])
        self.assertEqual(r["carried"]["lib/fprint"], "carried")
        self.assertTrue(os.path.isfile(os.path.join(self.new, "lib/fprint/alex/print")))

    def test_the_space_plan_counts_the_carried_trees(self):
        base = {"root": {"fstype": "btrfs", "usage": {"data_ratio": 1.0, "meta_ratio": 2.0, "global_reserve": 0,
                                                       "unallocated": 10 * GB, "data_size": 10 * GB,
                                                       "data_used": GB, "meta_size": GB, "meta_used": GB // 10,
                                                       "mixed": False}},
                "home": {"bytes": GB, "entries": 1000, "small_bytes": 0}}
        with_var = dict(base, var_carry={"lib/libvirt": {"bytes": 5 * GB, "entries": 2_000_000, "small_bytes": 7}})
        a, b = B.space_plan(base), B.space_plan(with_var)
        self.assertEqual(b["entries"] - a["entries"], 2_000_000)
        self.assertEqual(b["home"] - a["home"], 5 * GB)
        self.assertEqual(b["small_bytes"] - a["small_bytes"], 7)


class OldSide(unittest.TestCase):
    """mask_old_side / unmask_old_side: start masks the old side's timers and services; a rollback puts it back."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved = (B.run, B.SYSTEMD_ETC)
        B.SYSTEMD_ETC = self.d
        self.calls = []
        self.failed_units = set()   # units `systemctl is-failed` reports failed
        self.refuse = {}            # (verb, unit) -> the exit code of that systemctl (the unit is left as it was)
        # Only the update timer is running (the compactor's timer, say, was stopped by hand).
        self.active = {"rime-update-check.timer"}
        self.records = []           # every start record mask_old_side saved, in order
        self.on_stop = None

        def run(cmd, check=True, capture=True, **kw):
            self.calls.append(list(cmd))
            verb, unit = cmd[1], cmd[-1]
            if cmd[:3] == ["systemctl", "is-active", "--quiet"]:
                rc = 0 if unit in self.active else 3
            elif cmd[:3] == ["systemctl", "is-failed", "--quiet"]:
                rc = 0 if unit in self.failed_units else 1
            else:
                rc = self.refuse.get((verb, unit), 0)
                if verb == "stop" and not rc:
                    self.active.discard(unit)
                if verb == "start" and not rc:
                    self.active.add(unit)
            if verb == "stop" and self.on_stop:
                self.on_stop(unit)
            if check and rc:
                raise B.Failed(f"{' '.join(cmd)} exited {rc}")
            return B.subprocess.CompletedProcess(cmd, rc, "", "")
        B.run = run

    def tearDown(self):
        B.run, B.SYSTEMD_ETC = self.saved
        shutil.rmtree(self.d)

    def save(self, state):
        self.records.append(json.loads(json.dumps(state)))

    def mask(self, state):
        with contextlib.redirect_stdout(io.StringIO()):
            B.mask_old_side(state, lambda: self.save(state))

    def unmask(self, state):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            B.unmask_old_side(state)
        return err.getvalue()

    def test_a_unit_failed_before_start_is_left_failed_by_a_rollback(self):
        # The health gate must still see a failure start did not cause.
        self.failed_units.add("bootloader-update.service")
        state = {}
        self.mask(state)
        self.calls.clear()
        self.unmask(state)
        self.assertEqual(state["failed_before"], ["bootloader-update.service"])
        reset = next(c for c in self.calls if c[1] == "reset-failed")
        self.assertNotIn("bootloader-update.service", reset)
        self.assertIn("rime-update-check.timer", reset)

    def test_a_timer_that_does_not_stop_is_not_masked_under(self):
        self.refuse[("stop", "rime-update-check.timer")] = 1
        state = {}
        with self.assertRaises(B.Failed):
            self.mask(state)
        self.assertEqual(os.listdir(self.d), [])
        self.assertNotIn(["systemctl", "daemon-reload"], self.calls)

    def test_a_timer_the_image_does_not_have_does_not_stop_the_move(self):
        # `systemctl stop` exits 5 for a unit that is not loaded; it is not running, so nothing is masked under it.
        self.refuse[("stop", "rime-store-compact.timer")] = 5
        state = {}
        self.mask(state)
        self.assertEqual(sorted(state["masked"]), sorted(B.MASK_UNITS))
        self.assertEqual(state["timers_running"], ["rime-update-check.timer"])

    def test_the_record_names_a_running_timer_before_it_is_stopped(self):
        # A power loss right after the stop: the saved record must already say the timer was running.
        state = {}
        self.on_stop = lambda u: self.stops.append((u, list(self.records[-1]["timers_running"]) if self.records else []))
        self.stops = []
        self.mask(state)
        self.assertIn(("rime-update-check.timer", ["rime-update-check.timer"]), self.stops)

    def test_the_record_names_each_mask_before_it_is_made(self):
        # A power loss while saving the record: every link on disk is named by the last record that was saved.
        state, count = {}, []

        def save():
            count.append(1)
            if len(count) == len(B.OLD_SIDE_TIMERS) + 3:
                raise KeyboardInterrupt  # the machine stops while the record is written
            self.save(state)
        with self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            B.mask_old_side(state, save)
        links = set(os.listdir(self.d))
        self.assertEqual(len(links), 2)
        self.assertLessEqual(links, set(self.records[-1]["masked"]))

    def test_a_rollback_whose_systemctl_fails_finishes_and_says_so(self):
        state = {}
        self.mask(state)
        self.refuse[("start", "rime-update-check.timer")] = 1
        self.calls.clear()
        err = self.unmask(state)
        self.assertEqual(os.listdir(self.d), [])
        self.assertTrue(any(c[1] == "reset-failed" for c in self.calls))
        self.assertEqual(state["old_side_left"], ["systemctl start rime-update-check.timer exited 1"])
        self.assertIn("systemctl start rime-update-check.timer", err)

    def test_a_second_start_is_refused_while_one_runs(self):
        saved = B.RUN_DIR
        B.RUN_DIR = os.path.join(self.d, "run")
        try:
            first = B.start_lock()
            with self.assertRaises(B.Refused) as e:
                B.start_lock()
            self.assertEqual(e.exception.name, "start-running")
            first.close()
            B.start_lock().close()
        finally:
            B.RUN_DIR = saved

    def test_timers_stop_before_their_services_are_masked(self):
        # Masking the service a running timer triggers fails the timer ("Unit to trigger vanished").
        state = {}
        self.mask(state)
        stops = [i for i, c in enumerate(self.calls) if c[:2] == ["systemctl", "stop"]]
        reload = self.calls.index(["systemctl", "daemon-reload"])
        self.assertEqual(len(stops), 2)
        self.assertLess(max(stops), reload)
        self.assertEqual(sorted(state["masked"]), sorted(B.MASK_UNITS))
        self.assertEqual(state["timers_running"], ["rime-update-check.timer"])
        self.assertEqual(os.readlink(os.path.join(self.d, "rime-update-check.service")), "/dev/null")

    def test_a_rollback_leaves_nothing_failed_and_restarts_the_running_timers(self):
        state = {}
        self.mask(state)
        self.calls.clear()
        B.unmask_old_side(state)
        self.assertEqual(os.listdir(self.d), [])
        self.assertIn(["systemctl", "reset-failed", *state["masked"]], self.calls)
        self.assertIn(["systemctl", "start", "rime-update-check.timer"], self.calls)
        self.assertNotIn(["systemctl", "start", "rime-store-compact.timer"], self.calls)
        self.assertLess(self.calls.index(["systemctl", "daemon-reload"]),
                        self.calls.index(["systemctl", "start", "rime-update-check.timer"]))

    def test_a_mask_made_by_someone_else_is_kept(self):
        os.symlink("/dev/null", os.path.join(self.d, "bootloader-update.service"))
        state = {}
        self.mask(state)
        B.unmask_old_side(state)
        self.assertEqual(os.listdir(self.d), ["bootloader-update.service"])
        self.assertNotIn("bootloader-update.service", next(c for c in self.calls if c[1] == "reset-failed"))


class RestorePoint(unittest.TestCase):
    """test_restore_point: the restore test start runs on @pre-nixos when there is no off-disk backup."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.snap = os.path.join(self.d, "@pre-nixos")
        self.var = "/ostree/deploy/default/var"
        self.snap_home = os.path.join(self.snap, self.var.lstrip("/"), "home")
        self.live = os.path.join(self.d, "live-home")
        for i in range(10):
            for base in (self.snap_home, self.live):
                p = os.path.join(base, "u", f"d{i % 3}", f"f{i}")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                pathlib.Path(p).write_bytes(f"file {i}\n".encode() * 50)
                os.utime(p, ns=(10**18, 10**18 + i))
        self.saved = B.same_subvolume

    def tearDown(self):
        B.same_subvolume = self.saved
        shutil.rmtree(self.d)

    def restore_test(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return B.test_restore_point(self.snap, self.var, self.live)

    def test_equal_home_passes(self):
        got = self.restore_test()
        self.assertEqual((got["files"], got["sampled"], got["equal"], got["changed_since"]), (10, 10, 10, 0))

    def test_files_changed_since_are_not_failures(self):
        # The machine is in use while start runs: a file written after the snapshot has another size or mtime.
        p = os.path.join(self.live, "u", "d0", "f0")
        pathlib.Path(p).write_bytes(b"new content")
        os.unlink(os.path.join(self.live, "u", "d1", "f1"))
        got = self.restore_test()
        self.assertEqual((got["equal"], got["changed_since"]), (8, 2))

    def test_a_snapshot_that_reads_back_different_fails(self):
        p = os.path.join(self.snap_home, "u", "d2", "f2")
        st = os.stat(p)
        pathlib.Path(p).write_bytes(pathlib.Path(p).read_bytes().replace(b"file", b"FILE"))
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaisesRegex(B.Failed, "1 of 10 files differ"):
            self.restore_test()

    def test_nothing_compared_fails(self):
        for root, _, fs in os.walk(self.live):
            for n in fs:
                os.utime(os.path.join(root, n), ns=(1, 1))
        with self.assertRaisesRegex(B.Failed, "none of 10 sampled files could be compared"):
            self.restore_test()

    def test_a_snapshot_without_home_fails(self):
        shutil.rmtree(self.snap_home)
        with self.assertRaisesRegex(B.Failed, "does not hold home"):
            self.restore_test()

    def test_an_empty_placeholder_home_fails(self):
        # A nested subvolume shows as an empty directory in a snapshot of its parent, in another subvolume's place.
        B.same_subvolume = lambda top, path: not path.rstrip("/").endswith("/home")
        with self.assertRaisesRegex(B.Failed, "does not hold home"):
            self.restore_test()

    def test_an_empty_home_passes(self):
        for h in (self.snap_home, self.live):
            shutil.rmtree(h)
            os.makedirs(h)
        self.assertEqual(self.restore_test()["files"], 0)

    def test_an_empty_snapshot_of_a_full_home_fails(self):
        shutil.rmtree(self.snap_home)
        os.makedirs(self.snap_home)
        with self.assertRaisesRegex(B.Failed, "holds an empty home, and home is not empty"):
            self.restore_test()

    def test_a_subvolume_nested_in_home_fails(self):
        # Its place in the snapshot is an empty placeholder (inode 2): the snapshot does not hold that part of home.
        B.same_subvolume = lambda top, path: not path.rstrip("/").endswith("/u/d1")
        with self.assertRaisesRegex(B.Failed, "1 subvolume.s. nested in it are empty placeholders"):
            self.restore_test()

    def test_a_link_to_a_directory_elsewhere_is_not_a_placeholder(self):
        # A container layer in home holds absolute links to directories (etc/ssl/certs -> /etc/pki/tls/certs).
        # Followed, they land on another filesystem; the link itself is a name in the snapshot's own subvolume.
        for base in (self.snap_home, self.live):
            os.symlink("/proc", os.path.join(base, "u", "elsewhere"))
        link = os.path.join(self.snap_home, "u", "elsewhere")
        self.assertIs(B.same_subvolume(self.snap, link), False)  # the real check, followed, says "elsewhere"
        got = self.restore_test()
        self.assertEqual((got["files"], got["equal"]), (10, 10))

    def test_a_file_written_while_it_is_read_is_changed_since(self):
        live = os.path.join(self.live, "u", "d2", "f5")
        real = B.sha256_file

        def sha(p):
            h = real(p)
            if p == live:
                pathlib.Path(p).write_bytes(b"written while read\n")
                return "0" * 64
            return h
        B.sha256_file, saved = sha, B.sha256_file
        try:
            got = self.restore_test()
        finally:
            B.sha256_file = saved
        self.assertEqual((got["equal"], got["changed_since"]), (9, 1))

    def test_a_differing_file_name_is_escaped(self):
        name = os.path.join(self.snap_home, "u", "d0", "evil\x1b]0;x\x07")
        for base in (self.snap_home, self.live):
            p = os.path.join(base, os.path.relpath(name, self.snap_home))
            pathlib.Path(p).write_bytes(b"A" if base == self.snap_home else b"B")
            os.utime(p, ns=(10**18, 10**18))
        with self.assertRaises(B.Failed) as e:
            self.restore_test()
        self.assertNotIn("\x1b", str(e.exception))
        self.assertIn("evil\\x1b]0;x\\x07", str(e.exception))


class Undo(unittest.TestCase):
    """`undo`: takes back a finished move from the old (ostree) side, shaped like the first real move (2026-11-11): a
    pre-#164 record (no timers_running), the top level relabelled from apex-root, six units masked, @nixos holding the
    nested subvolumes a NixOS boot makes, custom.cfg with the hook's block AND the Secure Boot key block. Mutants
    undo-* (nix/tests/bridge.nix)."""

    NAMES = ("run", "mount", "STATE", "RUN_DIR", "SYSTEMD_ETC", "undo_facts", "mounted_subvols", "newest_change")
    SB = "### BEGIN rime-secureboot-key ###\nmenuentry 'Enrol the Rime OS Secure Boot key' {\n}\n### END rime-secureboot-key ###\n"
    HOOK = ("### BEGIN rime-boot (written by rime-boot; do not edit inside this block) ###\n"
            "if [ -f ${prefix}/rime-nixos.cfg ]; then\n  source ${prefix}/rime-nixos.cfg\nfi\n### END rime-boot ###\n")
    SUBS = ["@pre-nixos", "@nixos", "@nix", "@home", "@nixos/srv", "@nixos/var/lib/portables",
            "@nixos/var/lib/machines", "@nixos/var/tmp"]

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved = {n: getattr(B, n) for n in self.NAMES}
        B.STATE = os.path.join(self.d, "state")
        B.RUN_DIR = os.path.join(self.d, "run")
        B.SYSTEMD_ETC = os.path.join(self.d, "etc-systemd")
        os.makedirs(B.SYSTEMD_ETC)
        self.top = os.path.join(B.RUN_DIR, "top")
        for s in self.SUBS:
            os.makedirs(os.path.join(self.top, s), exist_ok=True)
        pathlib.Path(self.top, "@home/alex").mkdir()
        pathlib.Path(self.top, "@home/alex/notes.txt").write_text("before the move\n")
        g = os.path.join(self.top, "boot/grub2")
        os.makedirs(g)
        self.user = "menuentry 'Windows' {\n  chainloader /EFI/Microsoft/Boot/bootmgfw.efi\n}\n"
        pathlib.Path(g, "custom.cfg").write_text(self.user + self.HOOK + "\n" + self.SB)
        pathlib.Path(g, "rime-nixos.cfg").write_text("menuentry 'Rime (NixOS)' {}\n")
        pathlib.Path(g, "grub.cfg").write_text("ostree's\n")
        os.makedirs(os.path.join(self.top, "boot/rime/nixos"))
        pathlib.Path(self.top, "boot/rime/nixos/bzImage").write_text("k")
        pathlib.Path(self.top, "boot/loader").mkdir()
        self.masked = list(B.MASK_UNITS)
        for u in self.masked:
            os.symlink("/dev/null", os.path.join(B.SYSTEMD_ETC, u))
        # `done` a little in the future: everything the fixture made is from "before the move finished".
        self.done = (datetime_now() + 30)
        self.rec = {"started": iso(self.done - 600), "done": iso(self.done), "relabelled_from": "apex-root",
                    "masked": self.masked, "steps": ["old side", "fsck gate before", "snapshot @pre-nixos",
                                                     "home (reflink copy)", "install closure", "carry /etc (rime-hostlayer)",
                                                     "first activation and boot entry", "fsck gate after", "done"],
                    "topology": {"topology": "A"}, "backup": None}
        self.write_record()
        self.facts = {"mode": "live", "root": {"device": "/dev/nvme0n1p3", "label": "rime-root", "luks": None},
                      "boot": {"kind": "top-level-dir", "mounted": True}}
        B.undo_facts = lambda: copy.deepcopy(self.facts)
        B.mounted_subvols = lambda *a, **k: []
        self.calls, self.mounts = [], []
        self.fail_delete = None
        self.fail_cmd = None      # a systemctl command (as a list) that exits 1
        self.timer_saw = {}       # timer -> the record's `done` when it was started
        self.enabled = {"rime-update-check.timer", "rime-store-compact.timer"}
        B.mount = lambda *a: self.mounts.append(a)
        B.run = self.fake_run

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def fake_run(self, cmd, check=True, capture=True, **kw):
        cmd = list(cmd)
        self.calls.append(cmd)
        out, rc = "", 0
        if cmd[:3] == ["btrfs", "subvolume", "list"]:
            have = [s for s in self.SUBS if os.path.isdir(os.path.join(self.top, s))]
            out = "".join(f"ID {256 + i} gen 9 top level 5 path {s}\n" for i, s in enumerate(have))
        elif cmd[:3] == ["btrfs", "subvolume", "delete"]:
            rel = os.path.relpath(cmd[-1], self.top)
            if rel == self.fail_delete:
                rc = 1
            else:
                kids = [s for s in self.SUBS if s.startswith(rel + "/") and os.path.isdir(os.path.join(self.top, s))]
                if kids:
                    rc = 1  # btrfs refuses a subvolume that still holds one
                else:
                    shutil.rmtree(cmd[-1])
        elif cmd == self.fail_cmd:
            rc = 1
        elif cmd[:2] == ["systemctl", "start"]:
            self.timer_saw.setdefault(cmd[2], self.record().get("done"))  # the first start counts
        elif cmd[:3] == ["systemctl", "is-enabled", "--quiet"]:
            # as systemd answers: a masked unit is `masked` (exit 1), whatever its wants links say
            masked = os.path.islink(os.path.join(B.SYSTEMD_ETC, cmd[3]))
            rc = 0 if cmd[3] in self.enabled and not masked else 1
        if check and rc:
            raise B.subprocess.CalledProcessError(rc, cmd)
        return B.subprocess.CompletedProcess(cmd, rc, out, "")

    def write_record(self):
        os.makedirs(B.STATE, exist_ok=True)
        with open(os.path.join(B.STATE, "state.json"), "w") as f:
            json.dump(self.rec, f)

    def record(self):
        with open(os.path.join(B.STATE, "state.json")) as f:
            return json.load(f)

    def undo(self, yes=True):
        a = B.argparse.Namespace(cmd="undo", yes=yes, disk=[], backup=None, payload=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_undo(a)
        return rc, out.getvalue()

    def deleted(self):
        return [os.path.relpath(c[-1], self.top) for c in self.calls if c[:3] == ["btrfs", "subvolume", "delete"]]

    def assert_untouched(self):
        self.assertEqual(self.record(), self.rec)
        for s in self.SUBS:
            self.assertTrue(os.path.isdir(os.path.join(self.top, s)), s)
        self.assertIn(self.HOOK, pathlib.Path(self.top, "boot/grub2/custom.cfg").read_text())
        self.assertTrue(os.path.exists(os.path.join(self.top, "boot/grub2/rime-nixos.cfg")))
        self.assertFalse(os.path.lexists(os.path.join(self.top, "boot/grub2/custom.cfg.pre-undo")))
        self.assertEqual(self.deleted(), [])
        # the old side stays masked: no unmask, no reload, no timer started
        for u in self.masked:
            self.assertEqual(os.readlink(os.path.join(B.SYSTEMD_ETC, u)), "/dev/null", u)
        self.assertEqual([c for c in self.calls if c[:1] == ["systemctl"]], [])
        self.assertFalse([c for c in self.calls if c[:3] == ["btrfs", "filesystem", "label"]])

    def test_plan_changes_nothing(self):
        rc, out = self.undo(yes=False)
        self.assertEqual(rc, B.EXIT_OK)
        self.assertIn("nothing was changed", out)
        self.assertIn("rime-root -> apex-root", out)
        self.assertEqual(self.mounts[0][:2], ("-o", "ro,subvolid=5"), "a plan mounts the top level read-only")
        self.assert_untouched()
        self.assertTrue(all(os.path.islink(os.path.join(B.SYSTEMD_ETC, u)) for u in self.masked))

    def test_undo_of_the_l16_shaped_move(self):
        rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.mounts[0][:2], ("-o", "subvolid=5"))
        # every subvolume, nested ones before the one holding them, the restore point last
        order = self.deleted()
        self.assertEqual(sorted(order), sorted(self.SUBS))
        self.assertEqual(order[-1], "@pre-nixos")
        for kid in ("@nixos/srv", "@nixos/var/lib/portables", "@nixos/var/lib/machines", "@nixos/var/tmp"):
            self.assertLess(order.index(kid), order.index("@nixos"))
        for s in self.SUBS:
            self.assertFalse(os.path.exists(os.path.join(self.top, s)), s)
        # GRUB: the hook's block, menu file and kernels gone; the user's entry and the Secure Boot block byte for byte
        self.assertEqual(pathlib.Path(self.top, "boot/grub2/custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertFalse(os.path.lexists(os.path.join(self.top, "boot/grub2/rime-nixos.cfg")))
        self.assertFalse(os.path.lexists(os.path.join(self.top, "boot/rime")))
        self.assertTrue(os.path.isdir(os.path.join(self.top, "boot/loader")))
        self.assertEqual(pathlib.Path(self.top, "boot/grub2/grub.cfg").read_text(), "ostree's\n")
        # label (committed before the record says rolled back), masks, timers
        self.assertIn(["btrfs", "filesystem", "label", self.top, "apex-root"], self.calls)
        lab = self.calls.index(["btrfs", "filesystem", "label", self.top, "apex-root"])
        self.assertEqual(self.calls[lab + 1], ["btrfs", "filesystem", "sync", self.top])
        for u in self.masked:
            self.assertFalse(os.path.lexists(os.path.join(B.SYSTEMD_ETC, u)), u)
        for u in B.OLD_SIDE_TIMERS:
            self.assertIn(["systemctl", "start", u], self.calls)
            # started only once the record no longer says moved (a timer that fires at once reads it)
            self.assertIsNone(self.timer_saw[u], u)
        self.assertEqual(pathlib.Path(self.top, "boot/grub2/custom.cfg.pre-undo").read_text(),
                         self.user + self.HOOK + "\n" + self.SB)
        # the record: rolled back, so every bootc verb and a new start are allowed again
        rec = self.record()
        self.assertIsNone(rec["done"])
        self.assertEqual(rec["done_before_undo"], self.rec["done"])
        self.assertEqual(rec["failed"], B.UNDONE)
        self.assertEqual(rec["steps"][-2:], ["undo", "rolled back"])
        self.assertIsNone(B.record_refusal(B.start_record()))
        self.assertEqual(B.undo_record_refusal(rec)[0], "nothing-to-undo")
        self.assertIn(["umount", self.top], self.calls)

    def test_undo_on_a_read_only_boot(self):
        boot = ReadOnlyBoot(os.path.join(self.top, "boot"), [])
        with boot:
            rc, out = self.undo(yes=False)
            self.assertEqual((rc, boot.calls), (B.EXIT_OK, []), "a plan remounted /boot")
            rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual([list(c[1]) for c in boot.calls], [boot.RW, boot.RO])
        self.assertNotIn(self.HOOK, pathlib.Path(self.top, "boot/grub2/custom.cfg").read_text())
        self.assertFalse(os.path.lexists(os.path.join(self.top, "boot/grub2/rime-nixos.cfg")))

    def test_only_enabled_timers_start_for_an_old_record(self):
        self.enabled = {"rime-update-check.timer"}
        self.undo()
        self.assertIn(["systemctl", "start", "rime-update-check.timer"], self.calls)
        self.assertNotIn(["systemctl", "start", "rime-store-compact.timer"], self.calls)

    def test_a_record_naming_its_timers_is_followed(self):
        self.rec["timers_running"] = ["rime-store-compact.timer"]
        self.write_record()
        self.undo()
        self.assertIn(["systemctl", "start", "rime-store-compact.timer"], self.calls)
        self.assertNotIn(["systemctl", "start", "rime-update-check.timer"], self.calls)
        self.assertEqual(self.timer_saw, {"rime-store-compact.timer": None}, "a timer started while the record said moved")

    def test_a_stop_half_way_still_reads_as_moved_and_continues(self):
        self.fail_delete = "@home"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Failed) as e:
            self.undo()
        self.assertIn("run `rime migrate undo --yes` again", str(e.exception))
        rec = self.record()
        self.assertEqual(rec["done"], self.rec["done"], "the record said not-moved before the undo finished")
        self.assertEqual(rec["steps"][-1], "undo")
        self.assertEqual(B.record_refusal(rec)[0], "already-moved")
        self.assertTrue(os.path.isdir(os.path.join(self.top, "@pre-nixos")), "restore point deleted before the rest")
        self.assertTrue(all(os.path.islink(os.path.join(B.SYSTEMD_ETC, u)) for u in self.masked))
        self.fail_delete, self.calls = None, []
        rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), ["@home", "@pre-nixos"])
        self.assertEqual(self.record()["steps"][-3:], ["undo", "undo", "rolled back"])
        self.assertIsNone(B.record_refusal(B.start_record()))

    def refused(self, name):
        rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_REFUSED, out)
        self.assertIn(f"REFUSED [{name}]", out)
        self.assert_untouched()
        return out

    def test_refused_when_nixos_was_used(self):
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "good-boots.json").write_text(json.dumps({"boots": [{"boot_id": "a"}]}))
        self.refused("nixos-used")

    def test_refused_when_home_changed_after_the_move(self):
        self.rec["done"] = iso(datetime_now() - 3600)
        self.write_record()
        out = self.refused("home-changed-since-move")
        self.assertIn("@home", out)

    def test_a_deleted_file_counts_as_a_change(self):
        home = os.path.join(self.top, "@home")
        B.time.sleep(0.02)
        t = datetime_now()
        B.time.sleep(0.02)
        self.assertIsNone(B.newest_change(home, t))
        p = pathlib.Path(home, "alex/notes.txt")
        os.utime(p, (0, 0))  # mtime can be set back; ctime cannot, and the utime itself is a change
        self.assertEqual(B.newest_change(home, t), str(p))
        p.unlink()
        self.assertEqual(B.newest_change(home, t), os.path.join(home, "alex"))

    def test_refused_after_finish(self):
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "finish.json").write_text("{}")
        self.refused("finished")

    def test_refused_while_a_subvolume_is_mounted(self):
        B.mounted_subvols = lambda *a, **k: [("@home", "/mnt/x")]
        self.refused("subvolume-in-use")

    def test_refused_off_ostree(self):
        self.facts = {"mode": "not-ostree"}
        with self.assertRaises(B.Refused) as e:
            self.undo()
        self.assertEqual(e.exception.name, "not-live")

    def test_records_undo_does_not_take(self):
        os.unlink(os.path.join(B.STATE, "state.json"))
        with self.assertRaises(B.Refused) as e:
            self.undo()
        self.assertEqual(e.exception.name, "nothing-to-undo")
        self.rec.update(done=None, failed="", steps=["old side", "rolled back"])
        self.write_record()
        with self.assertRaises(B.Refused) as e:
            self.undo()
        self.assertEqual(e.exception.name, "nothing-to-undo")
        self.rec.update(steps=["old side", "install closure"])
        del self.rec["failed"]
        self.write_record()
        with self.assertRaises(B.Refused) as e:
            self.undo()
        self.assertEqual(e.exception.name, "start-unfinished")

    def set_custom(self, text):
        pathlib.Path(self.top, "boot/grub2/custom.cfg").write_text(text)

    def custom(self):
        return pathlib.Path(self.top, "boot/grub2/custom.cfg").read_text()

    def test_hook_block_alone_before_the_secure_boot_block_leaves_no_empty_line(self):
        # the first real move: custom.cfg held only the Secure Boot block; the hook's block went in front of it, and
        # the Secure Boot writer put one empty line between them
        self.set_custom(self.HOOK + "\n" + self.SB)
        rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.custom(), self.SB)

    def test_an_empty_line_the_user_wrote_stays(self):
        self.set_custom(self.user + "\n" + self.HOOK + "\n" + self.SB)
        self.assertEqual(self.undo()[0], B.EXIT_OK)
        self.assertEqual(self.custom(), self.user + "\n" + self.SB)
        self.set_custom(self.user + self.HOOK + "\n\n" + self.SB)
        self.assertEqual(B.hook_block_span(self.custom()), (len(self.user), len(self.user + self.HOOK)))

    def test_a_large_custom_cfg_is_kept_whole(self):
        tail = "".join(f"menuentry 'entry {i}' {{\n  echo {'x' * 60}\n}}\n" for i in range(20000))
        self.assertGreater(len(tail), 1 << 20)
        self.set_custom(self.user + self.HOOK + tail)
        self.assertEqual(self.undo()[0], B.EXIT_OK)
        self.assertEqual(self.custom(), self.user + tail)

    def test_refused_when_the_hook_block_is_unclear(self):
        begin, end = self.HOOK.splitlines(keepends=True)[0], "### END rime-boot ###\n"
        cases = {
            "no END": self.user + begin + "  source x\n" + self.SB,
            "no BEGIN": self.user + "  source x\n" + end + self.SB,
            "two blocks": self.HOOK + self.user + self.HOOK,
            "END before BEGIN": end + self.user + begin,
            "another block inside": begin + self.SB + end,
        }
        for why, text in cases.items():
            with self.subTest(why):
                self.set_custom(text)
                self.calls = []
                rc, out = self.undo()
                self.assertEqual(rc, B.EXIT_REFUSED, out)
                self.assertIn("REFUSED [boot-hook-block-unclear]", out)
                self.assertEqual(self.custom(), text)
                self.assertEqual(self.deleted(), [])
                self.assertEqual(self.record(), self.rec)

    def test_refused_when_boot_is_not_mounted(self):
        self.facts["boot"]["mounted"] = False
        self.refused("boot-unmounted")

    def test_refused_when_home_cannot_be_read_whole(self):
        def unreadable(*a):
            raise B.Unreadable("@home/alex: Permission denied")
        B.newest_change = unreadable
        self.refused("home-unreadable")

    def test_newest_change_fails_closed(self):
        home = os.path.join(self.top, "@home")
        real = B.os.scandir
        B.os.scandir = lambda d: (_ for _ in ()).throw(PermissionError(13, "Permission denied")) \
            if d.endswith("alex") else real(d)
        try:
            with self.assertRaises(B.Unreadable):
                B.newest_change(home, datetime_now() + 60)
        finally:
            B.os.scandir = real

    def test_refused_when_mountinfo_cannot_be_read(self):
        with self.assertRaises(B.Unreadable):
            self.saved["mounted_subvols"]({"/dev/x"}, B.UNDO_SUBVOLS, os.path.join(self.d, "no-such-mountinfo"))

        def unreadable(*a, **k):
            raise B.Unreadable("/proc/self/mountinfo: Permission denied")
        B.mounted_subvols = unreadable
        self.refused("mounts-unreadable")

    def test_a_filesystem_that_had_no_label_gets_none_back(self):
        self.rec["relabelled_from"] = None
        self.write_record()
        rc, out = self.undo(yes=False)
        self.assertIn("rime-root -> (none)", out)
        self.assertEqual(self.undo()[0], B.EXIT_OK)
        self.assertIn(["btrfs", "filesystem", "label", self.top, ""], self.calls)

    def test_a_record_that_never_relabelled_keeps_the_label(self):
        del self.rec["relabelled_from"]
        self.write_record()
        self.assertEqual(self.undo()[0], B.EXIT_OK)
        self.assertFalse([c for c in self.calls if c[:3] == ["btrfs", "filesystem", "label"]])

    def test_an_unmask_that_fails_stops_the_undo_before_it_says_undone(self):
        self.fail_cmd = ["systemctl", "daemon-reload"]
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Failed):
            self.undo()
        rec = self.record()
        self.assertEqual(rec["done"], self.rec["done"])
        self.assertIn("systemctl daemon-reload exited 1", rec["old_side_left"])
        self.assertFalse([c for c in self.calls if c[:2] == ["systemctl", "start"]])
        self.fail_cmd, self.calls = None, []
        rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertIsNone(self.record()["done"])

    def test_a_timer_that_does_not_start_is_reported(self):
        self.fail_cmd = ["systemctl", "start", "rime-store-compact.timer"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc, out = self.undo()
        self.assertEqual(rc, B.EXIT_FAILED, out)
        self.assertIn("sudo systemctl start rime-store-compact.timer", err.getvalue())
        rec = self.record()
        self.assertIsNone(rec["done"], "the disk is undone; the record says so")
        self.assertEqual(rec["steps"][-1], "rolled back")
        self.assertIn("systemctl start rime-store-compact.timer exited 1", rec["old_side_left"])

    def test_the_record_is_replaced_whole(self):
        self.undo()
        self.assertEqual(sorted(os.listdir(B.STATE)), ["state.json"])

    def test_mounted_subvols_reads_mountinfo(self):
        mi = os.path.join(self.d, "mountinfo")
        pathlib.Path(mi).write_text(
            "29 1 0:26 /ostree/deploy/default/deploy/abc.0 /sysroot rw - btrfs /dev/nvme0n1p3 rw\n"
            "30 1 0:26 /@home/alex /mnt/a\\040b rw - btrfs /dev/nvme0n1p3 rw\n"
            "31 1 0:26 /@homework /mnt/c rw - btrfs /dev/nvme0n1p3 rw\n"
            "32 1 0:27 /@nixos /mnt/d rw - btrfs /dev/sdb1 rw\n")
        self.assertEqual(self.saved["mounted_subvols"]({"/dev/nvme0n1p3"}, B.UNDO_SUBVOLS, mi), [("@home", "/mnt/a\\040b")])


def datetime_now():
    return B.time.time()


def iso(t):
    return B.datetime.datetime.fromtimestamp(t, B.datetime.timezone.utc).isoformat()



class Recover(unittest.TestCase):
    """`recover` (rime-migrate-recover.service, at every bootc boot): a start the power took, i.e. a record with
    neither `done` nor `rolled back`. Before the boot entry it removes what the start made as the start's own
    rollback would; after it (custom.cfg's block or rime-nixos.cfg written) it refuses by name and touches nothing.
    The fixture is Undo's disk, with the record and the boot side of a start that stopped at `install closure`."""

    NAMES, SB, HOOK, SUBS = Undo.NAMES, Undo.SB, Undo.HOOK, ["@pre-nixos", "@nixos", "@nix", "@home"]
    tearDown, fake_run, write_record, record, deleted = (Undo.tearDown, Undo.fake_run, Undo.write_record,
                                                         Undo.record, Undo.deleted)

    def setUp(self):
        Undo.setUp(self)
        g = os.path.join(self.top, "boot/grub2")
        # the start never reached the boot entry: custom.cfg as the user had it, no menu file; the hook may have
        # copied a kernel already (rime-boot writes kernels before the menu)
        pathlib.Path(g, "custom.cfg").write_text(self.user + "\n" + self.SB)
        os.unlink(os.path.join(g, "rime-nixos.cfg"))
        self.rec = {"started": iso(self.done - 600), "relabelled_from": "apex-root", "masked": self.masked,
                    "timers_running": ["rime-update-check.timer"],
                    "steps": ["old side", "fsck gate before", "snapshot @pre-nixos", "home (reflink copy)",
                              "install closure"],
                    "topology": {"topology": "A"}, "backup": None}
        self.write_record()

    def recover(self):
        a = B.argparse.Namespace(cmd="recover", disk=[], backup=None, payload=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_recover(a)
        return rc, out.getvalue()

    def test_an_unfinished_start_before_its_boot_entry_is_rolled_back(self):
        self.assertEqual(B.record_refusal(B.start_record())[0], "start-unfinished")
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        order = self.deleted()
        self.assertEqual(sorted(order), sorted(self.SUBS))
        self.assertEqual(order[-1], "@pre-nixos", "the restore point went before the rest")
        for sub in self.SUBS:
            self.assertFalse(os.path.exists(os.path.join(self.top, sub)), sub)
        self.assertEqual(pathlib.Path(self.top, "boot/grub2/custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertFalse(os.path.lexists(os.path.join(self.top, "boot/rime")), "the hook's kernel stayed")
        self.assertEqual(pathlib.Path(self.top, "boot/grub2/grub.cfg").read_text(), "ostree's\n")
        self.assertIn(["btrfs", "filesystem", "label", self.top, "apex-root"], self.calls)
        # committed before the record says rolled back: deletes with --commit-after, the label followed by a sync
        deletes = [c for c in self.calls if c[:3] == ["btrfs", "subvolume", "delete"]]
        self.assertEqual(len(deletes), len(self.SUBS))
        for c in deletes:
            self.assertEqual(c[3], "--commit-after", c)
        lab = self.calls.index(["btrfs", "filesystem", "label", self.top, "apex-root"])
        self.assertEqual(self.calls[lab + 1], ["btrfs", "filesystem", "sync", self.top])
        for u in self.masked:
            self.assertFalse(os.path.lexists(os.path.join(B.SYSTEMD_ETC, u)), u)
        self.assertIn(["systemctl", "start", "--no-block", "rime-update-check.timer"], self.calls)
        rec = self.record()
        self.assertEqual(rec["failed"], B.RECOVERED)
        self.assertEqual(rec["steps"][-2:], ["recover", "rolled back"])
        self.assertIsNone(B.record_refusal(B.start_record()), "rime update and a new start are still refused")
        self.assertIn(["umount", self.top], self.calls)
        # a second boot: nothing left to do, nothing touched
        self.calls = []
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK)
        self.assertIn("nothing to recover", out)
        self.assertEqual(self.calls, [])

    def test_recover_with_nothing_on_a_boot_that_cannot_be_written(self):
        shutil.rmtree(os.path.join(self.top, "boot/rime"))
        boot = ReadOnlyBoot(os.path.join(self.top, "boot"), [], stuck=True)
        with boot:
            rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(boot.calls, [])
        self.assertEqual(self.record()["steps"][-1], "rolled back")

    def test_recover_on_a_read_only_boot(self):
        # a start the power took after it armed the fallback: its blocks are in custom.cfg, on a /boot mounted `ro`
        g = pathlib.Path(self.top, "boot/grub2/custom.cfg")
        old = g.read_text()
        g.write_text(B.custom_with_fallback(old))
        self.rec["fallback"] = "armed"
        self.write_record()
        boot = ReadOnlyBoot(os.path.join(self.top, "boot"), [])
        state, B.fallback_state = B.fallback_state, lambda: "armed"
        try:
            with boot:
                rc, out = self.recover()
        finally:
            B.fallback_state = state
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.record()["steps"][-1], "rolled back")
        self.assertNotIn("rime-migrate-fallback", g.read_text())
        self.assertTrue(boot.ro)

    def test_a_timer_starts_only_once_the_record_is_rolled_back(self):
        saw = {}
        real = self.fake_run

        def spy(cmd, *a, **k):
            if list(cmd[:2]) == ["systemctl", "start"]:
                saw.setdefault(cmd[-1], (self.record()["steps"][-1], "--no-block" in cmd))   # the first start counts
            return real(cmd, *a, **k)
        B.run = spy
        self.recover()
        # queued, not waited for: rime-migrate-recover.service is ordered before rime-update-check.timer, and a
        # waiting `systemctl start` of it from inside that unit waits for the unit itself (measured in a KVM guest)
        self.assertEqual(saw, {"rime-update-check.timer": ("rolled back", True)})

    def test_past_the_commit_point_nothing_is_removed(self):
        for what in ("block", "menu"):
            g = os.path.join(self.top, "boot/grub2")
            if what == "block":
                pathlib.Path(g, "custom.cfg").write_text(self.user + self.HOOK + "\n" + self.SB)
            else:
                pathlib.Path(g, "custom.cfg").write_text(self.user + "\n" + self.SB)
                pathlib.Path(g, "rime-nixos.cfg").write_text("menuentry 'Rime (NixOS)' {}\n")
            self.calls = []
            self.write_record()
            # M3 (2026-12-16): the move stands, so the record is completed (never a unit failed at every start) and
            # nothing is taken back; it says the checks after the commit point did not run
            rc, out = self.recover()
            self.assertEqual(rc, B.EXIT_OK, (what, out))
            rec = self.record()
            self.assertIsNotNone(rec["done"], what)
            self.assertIn("did not run", rec["completed_after_cut"], what)
            self.assertIsNone(B.undo_record_refusal(rec), what)
            self.assertEqual(self.deleted(), [], what)
            for sub in self.SUBS:
                self.assertTrue(os.path.isdir(os.path.join(self.top, sub)), (what, sub))
            self.assertEqual([c for c in self.calls if c[:1] == ["systemctl"]], [], what)
            self.assertTrue(all(os.path.islink(os.path.join(B.SYSTEMD_ETC, u)) for u in self.masked), what)

    def test_finished_rolled_back_or_absent_records_are_left_alone(self):
        for rec in ({"done": iso(self.done), "steps": ["done"]},
                    {"failed": "x", "steps": ["old side", "rolled back"]},
                    {"failed": B.UNDONE, "done": None, "steps": ["done", "undo", "rolled back"]}, None):
            if rec is None:
                os.unlink(os.path.join(B.STATE, "state.json"))
            else:
                self.rec = rec
                self.write_record()
            self.calls, self.mounts = [], []
            rc, out = self.recover()
            self.assertEqual(rc, B.EXIT_OK, rec)
            self.assertIn("nothing to recover", out)
            self.assertEqual((self.calls, self.mounts), ([], []), rec)

    def test_an_unreadable_record_is_refused_untouched(self):
        with open(os.path.join(B.STATE, "state.json"), "w") as f:
            f.write("{half a rec")
        with self.assertRaises(B.Refused) as e:
            self.recover()
        self.assertEqual(e.exception.name, "start-record-unreadable")
        self.assertEqual(self.calls, [])

    def test_never_under_a_running_start(self):
        lock = B.start_lock()   # what a running start holds
        try:
            with self.assertRaises(B.Refused) as e:
                self.recover()
            self.assertEqual(e.exception.name, "start-running")
            self.assertEqual(self.deleted(), [])
        finally:
            lock.close()

    def test_a_recover_the_power_also_took_continues(self):
        self.fail_delete = "@nix"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.subprocess.CalledProcessError):
            self.recover()
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "recover")
        self.assertEqual(B.record_refusal(rec)[0], "start-unfinished", "it said rolled back before it was")
        self.assertTrue(os.path.isdir(os.path.join(self.top, "@pre-nixos")), "restore point deleted before the rest")
        self.fail_delete, self.calls = None, []
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertIsNone(B.record_refusal(B.start_record()))
        for sub in self.SUBS:
            self.assertFalse(os.path.exists(os.path.join(self.top, sub)), sub)

    def test_mounted_subvolumes_are_refused(self):
        B.mounted_subvols = lambda *a, **k: [("@nixos", "/mnt")]
        with self.assertRaises(B.Refused) as e:
            self.recover()
        self.assertEqual(e.exception.name, "subvolume-in-use")
        self.assertEqual(self.deleted(), [])



def rime_boot_module():
    """nix/pkgs/rime-boot/rime-boot.py, found upward from this file (the repository copy and the Nix package's copy sit
    at different depths), or None when this tree does not carry it."""
    d = os.path.dirname(os.path.abspath(__file__))
    for _ in range(6):
        cand = os.path.join(d, "nix", "pkgs", "rime-boot", "rime-boot.py")
        if os.path.isfile(cand):
            loader = importlib.machinery.SourceFileLoader("rime_boot_for_bridge_tests", cand)
            spec = importlib.util.spec_from_loader("rime_boot_for_bridge_tests", loader)
            mod = importlib.util.module_from_spec(spec)
            loader.exec_module(mod)
            return mod
        d = os.path.dirname(d)
    return None


class BootEnvRead(unittest.TestCase):
    """boot_env_read through the real Mounts. A read-only mount of the ESP fails while another mount holds it
    read-write ("would change RO state"): at boot (KVM guests, out of lsblk's sight), and for good on a machine with
    two ESPs (Rime's mounted read-write at /boot/efi by the installer)."""

    ENV = {"rime_move": "tried2", "rime_boot_ok": "0"}

    def setUp(self):
        self.saved = {n: getattr(B, n) for n in ("run", "ESP_MOUNT_WAIT", "ESP_MOUNT_TRIES")}
        B.ESP_MOUNT_WAIT = 0
        self.fail = {"ro": 0, "rw": 0}
        self.mounts = []
        self.d = tempfile.mkdtemp()

        def run(cmd, check=True, **k):
            cmd = list(cmd)
            if cmd[0] == "mount":
                self.mounts.append(cmd)
                kind = cmd[4].split(",")[0]
                if sum(m[4].split(",")[0] == kind for m in self.mounts) <= self.fail[kind]:
                    return B.subprocess.CompletedProcess(cmd, 32, "", "mount: would change RO state")
                self.env_in(cmd[-1])
            elif cmd[0] == "umount":
                shutil.rmtree(os.path.join(cmd[-1], "EFI"), ignore_errors=True)
            return B.subprocess.CompletedProcess(cmd, 0, "", "")
        B.run = run

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(B, n, v)
        shutil.rmtree(self.d)

    def env_in(self, top):
        d = os.path.join(top, "EFI", "rime")
        os.makedirs(d)
        pathlib.Path(d, "boot.env").write_bytes(B.envblock(self.ENV))

    def read(self, dev):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = B.boot_env_read(dev)
        return got, out.getvalue()

    def test_an_esp_already_mounted_is_read_where_it_is(self):
        # two ESPs: the installer mounts Rime's read-write at /boot/efi for good, so no read-only mount ever works
        self.env_in(self.d)
        self.fail = {"ro": 99, "rw": 99}
        got, out = self.read({"name": "/dev/vda2", "mountpoints": [None, self.d]})
        self.assertEqual(got, self.ENV)
        self.assertEqual(self.mounts, [])

    def test_an_esp_held_read_write_out_of_sight_is_read_through_a_read_write_mount(self):
        self.fail = {"ro": 99, "rw": 0}
        got, out = self.read({"name": "/dev/vda2", "mountpoints": [None]})
        self.assertEqual(got, self.ENV)
        self.assertEqual([m[4] for m in self.mounts], ["ro", "rw,nodev,nosuid,noexec"])
        self.assertIn("could not be mounted read-only (mount: would change RO state)", out)

    def test_an_esp_that_cannot_be_mounted_for_a_moment_is_read_after_a_retry(self):
        self.fail = {"ro": 3, "rw": 3}
        got, out = self.read({"name": "/dev/vda2"})
        self.assertEqual(got, self.ENV)
        self.assertEqual([m[4].split(",")[0] for m in self.mounts], ["ro", "rw"] * 3 + ["ro"])
        self.assertEqual(out.count("also not"), 3)

    def test_an_esp_that_never_mounts_reads_as_nothing_after_every_try(self):
        self.fail = {"ro": 99, "rw": 99}
        got, out = self.read({"name": "/dev/vda2"})
        self.assertIsNone(got)
        self.assertEqual(len(self.mounts), 2 * B.ESP_MOUNT_TRIES)
        self.assertGreaterEqual(B.ESP_MOUNT_TRIES, 5)


class Fallback(unittest.TestCase):
    """B1, the automatic fallback: start arms it before its commit point (EFI/rime/boot.env on the boot loader's ESP and
    custom.cfg's fallback blocks around rime-boot's include block); GRUB counts NixOS starts that never got to
    rime-boot mark-good and puts the old system back after two; recover, at that boot, takes the move back. The GRUB
    side runs only in firmware (nix/probe/ovmf/bridge/sunset-drive.py, scenario first-boot-fails); here: the files,
    the order rime-boot keeps, and what recover and undo do with the state."""

    NAMES = Undo.NAMES + ("fallback_state", "loader_esp", "boot_env_set", "cmd_undo")
    SB, HOOK, SUBS = Undo.SB, Undo.HOOK, Undo.SUBS
    tearDown, fake_run, write_record, record, deleted = (Undo.tearDown, Undo.fake_run, Undo.write_record,
                                                         Undo.record, Undo.deleted)

    def setUp(self):
        Undo.setUp(self)
        self.g = os.path.join(self.top, "boot/grub2")
        self.custom = self.user + B.FALLBACK_BLOCK + self.HOOK + B.FALLBACK_APPLY_BLOCK + "\n" + self.SB
        pathlib.Path(self.g, "custom.cfg").write_text(self.custom)
        self.rec["fallback"] = "armed"
        self.write_record()
        self.state = "fellback"
        B.fallback_state = lambda: self.state

    def recover(self):
        a = B.argparse.Namespace(cmd="recover", disk=[], backup=None, payload=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_recover(a)
        return rc, out.getvalue()

    def test_a_count_recover_cannot_read_fails_the_unit_and_changes_nothing(self):
        # an armed fallback whose boot.env cannot be read (a KVM guest's ESP held read-write at boot) must not read as
        # "nothing to recover": that silently skips a take-back, or the give-back of a start picked from the menu
        self.state = None
        with self.assertRaises(B.Failed) as e:
            self.recover()
        self.assertIn("cannot be read", str(e.exception))
        self.assertEqual(self.deleted(), [])
        rec = self.record()
        self.assertNotIn("failed", rec)
        self.assertEqual(rec["fallback"], "armed")

    def test_the_include_block_is_rime_boots_byte_for_byte(self):
        rb = rime_boot_module()
        if rb is None:
            self.skipTest("nix/pkgs/rime-boot/rime-boot.py is not in this tree")
        self.assertEqual(B.INCLUDE_BLOCK, rb.INCLUDE_BLOCK)
        self.assertEqual(B.INCLUDE_BLOCK, self.HOOK)
        self.assertEqual(tuple(B.BOOT_ENV_REL), tuple(rb.GOOD_ENV_REL))
        self.assertEqual(B.LOADER_GUID, rb.LOADER_GUID)
        self.assertEqual(B.envblock({"a": "1"}), rb.envblock({"a": "1"}))

    def test_rime_boot_keeps_the_fallback_blocks_around_its_own(self):
        # every later switch-to-configuration rewrites custom.cfg: its block in place, the rest byte for byte, the
        # Secure Boot block to the end; the fallback block must stay before it and the apply block after it
        rb = rime_boot_module()
        if rb is None:
            self.skipTest("nix/pkgs/rime-boot/rime-boot.py is not in this tree")
        for old in (None, "", self.user, self.user + "\n" + self.SB):
            new = B.custom_with_fallback(old)
            for sb in (False, True):
                out = rb.custom_cfg(new, sb)
                self.assertEqual(rb.custom_cfg(out, sb), out, "not a fixed point")
                a, h, z = out.index(B.FB_BEGIN), out.index(self.HOOK), out.index(B.FB_APPLY_BEGIN)
                self.assertLess(a, h)
                self.assertLess(h, z)
                self.assertEqual(out.count(self.HOOK), 1)
                if sb:
                    self.assertGreater(out.index(rb.SB_BEGIN), z, "the Secure Boot block is not last")
                # the blocks hold no menu entry: rime-boot still hides the menu after a good start
                self.assertEqual(rb.other_entries(out), bool(old and "menuentry" in old))

    def test_start_refuses_to_write_over_an_existing_rime_boot_block(self):
        with self.assertRaises(B.Refused) as e:
            B.custom_with_fallback(self.user + self.HOOK)
        self.assertEqual(e.exception.name, "boot-hook-present")

    def test_the_boot_env_keeps_its_other_names_and_is_rewritten_in_place(self):
        esp = os.path.join(B.RUN_DIR, "esp")
        envdir = os.path.join(esp, "EFI", "rime")
        os.makedirs(envdir)
        old = B.envblock({"rime_boot_ok": "1", "other": "x"})
        pathlib.Path(envdir, "boot.env").write_bytes(old)
        ino = os.stat(os.path.join(envdir, "boot.env")).st_ino
        got = B.boot_env_set({"name": "/dev/vda1"}, {B.MOVE_VAR: "armed", "rime_boot_ok": "0"})
        self.assertEqual(got, {"rime_boot_ok": "0", "other": "x", B.MOVE_VAR: "armed"})
        data = pathlib.Path(envdir, "boot.env").read_bytes()
        self.assertEqual(len(data), B.ENVBLK_SIZE)
        self.assertEqual(B.parse_envblock(data), got)
        self.assertEqual(os.stat(os.path.join(envdir, "boot.env")).st_ino, ino, "not rewritten in place")
        self.assertIn(["mount", "-t", "vfat", "-o", "rw,nodev,nosuid,noexec", "/dev/vda1", esp], self.calls)
        self.assertIn(["umount", esp], self.calls)

    def test_the_boot_env_is_never_written_on_windows_esp(self):
        esp = os.path.join(B.RUN_DIR, "esp")
        os.makedirs(os.path.join(esp, "EFI", "Microsoft", "Boot"))
        pathlib.Path(esp, "EFI", "Microsoft", "Boot", "bootmgfw.efi").write_bytes(b"MZ")
        with self.assertRaises(B.Failed):
            B.boot_env_set({"name": "/dev/vda1"}, {B.MOVE_VAR: "armed"})
        self.assertFalse(os.path.exists(os.path.join(esp, "EFI", "rime")))
        self.assertIn(["umount", esp], self.calls)

    def test_undo_takes_the_fallback_blocks_out_with_rime_boots(self):
        removed = B.undo_boot_hook(os.path.join(self.top, "boot"))
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertIn("custom.cfg rime-boot block and the fallback blocks", removed)

    def test_a_finished_move_grub_fell_back_from_is_taken_back_at_that_boot(self):
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        rec = self.record()
        self.assertIsNone(rec["done"])
        self.assertEqual(rec["failed"], B.UNDONE)
        self.assertEqual(rec["fallback"], "fellback")
        self.assertEqual(rec["steps"][-2:], ["undo", "rolled back"])
        self.assertIsNone(B.record_refusal(B.start_record()), "rime update is still refused")
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertFalse(os.path.lexists(os.path.join(self.g, "rime-nixos.cfg")))
        for sub in ("@nixos", "@nix", "@home", "@pre-nixos"):
            self.assertFalse(os.path.exists(os.path.join(self.top, sub)), sub)
        # every delete is committed before the record says so: a power cut after the fsynced record must not bring
        # a subvolume back (a KVM guest did, 2026-12-15)
        deletes = [c for c in self.calls if c[:3] == ["btrfs", "subvolume", "delete"]]
        self.assertGreaterEqual(len(deletes), 4)
        for c in deletes:
            self.assertEqual(c[3], "--commit-after", c)
        # from the recover unit the timers are queued, never waited for (it is ordered before them)
        self.assertIn(["systemctl", "start", "--no-block", "rime-update-check.timer"], self.calls)
        self.assertNotIn(["systemctl", "start", "rime-update-check.timer"], self.calls)

    def fake_env(self, fail=None):
        """loader_esp and boot_env_set faked: the boot.env writes recover makes, in order."""
        self.env_writes = []
        B.loader_esp = lambda: {"name": "/dev/vda1"}

        def env_set(dev, values):
            if fail:
                raise B.Failed(fail)
            self.env_writes.append((dev["name"], dict(values)))
            return values
        B.boot_env_set = env_set

    def test_nothing_is_taken_back_until_grub_fell_back(self):
        self.fake_env()
        # (an unreadable count, None, fails the unit: test_a_count_recover_cannot_read_fails_the_unit_and_changes_nothing)
        for state in ("armed", "tried1", "tried2", "blessed"):
            self.state = state
            self.calls = []
            rc, out = self.recover()
            self.assertEqual(rc, B.EXIT_OK, out)
            self.assertEqual(self.deleted(), [], state)
            self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.custom)
            self.assertIsNotNone(self.record()["done"])
            if state not in ("tried1", "tried2"):
                self.assertIn("nothing to recover", out)

    def test_a_start_of_this_system_chosen_from_the_menu_is_given_back(self):
        # GRUB counted the start before its menu; NixOS is the default, so this system runs mid-count only when it was
        # chosen by hand: that start is not a failed NixOS start
        self.fake_env()
        for state, back in (("tried1", "armed"), ("tried2", "tried1")):
            self.state, self.env_writes = state, []
            rc, out = self.recover()
            self.assertEqual(rc, B.EXIT_OK, out)
            self.assertEqual(self.env_writes, [("/dev/vda1", {B.MOVE_VAR: back})], state)
            self.assertIn(f"count goes back to {back}", out)
            self.assertEqual(self.deleted(), [])
            self.assertIsNotNone(self.record()["done"])
        for state in ("armed", "blessed", None):
            self.state, self.env_writes = state, []
            try:
                self.recover()
            except B.Failed:
                self.assertIsNone(state)
            self.assertEqual(self.env_writes, [], state)

    def test_no_count_is_given_back_to_a_record_that_never_armed_the_fallback(self):
        self.fake_env()
        del self.rec["fallback"]
        self.write_record()
        self.state = "tried2"
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.env_writes, [])

    def test_a_count_that_cannot_be_given_back_fails_the_unit(self):
        self.fake_env(fail="the ESP is read-only")
        self.state = "tried1"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Failed):
            self.recover()
        self.assertIsNotNone(self.record()["done"])
        self.assertEqual(self.deleted(), [])

    def test_a_record_that_never_armed_the_fallback_is_left_alone(self):
        del self.rec["fallback"]
        self.write_record()
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [])
        self.assertIsNotNone(self.record()["done"])

    def good_boots(self, text=None, login=True):
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "good-boots.json").write_text(
            text if text is not None else json.dumps({"boots": [{"boot_id": "b1", "at": "2026-12-15T01:00:00Z"}]}))
        if login:   # H3: a person logged in at the greeter (rime-migrate-first-login.service)
            pathlib.Path(nb, "first-login.json").write_text(json.dumps({"user": "alex", "uid": 1000}))

    def test_a_nixos_that_reached_multi_user_but_no_login_is_taken_back(self):
        # H3: multi-user.target with a greeter nobody got past is not a good start. Blessing it here would leave the
        # machine on it with no fallback left; it is taken back (nobody logged in: nothing kept for a home)
        self.fake_env()
        self.good_boots(login=False)
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertNotIn(("/dev/vda1", {B.MOVE_VAR: "blessed"}), self.env_writes)
        rec = self.record()
        self.assertEqual(rec["steps"][-1], "rolled back")
        self.assertNotIn("home-changed-since-move", json.dumps(rec.get("fallback_kept")))

    def test_a_nixos_that_started_but_could_not_record_it_is_blessed_not_taken_back(self):
        # NixOS reached multi-user.target (its good-boots.json) but rime-boot mark-good could not write the ESP:
        # GRUB fell back although NixOS works. Nothing is taken back; the count says blessed, so NixOS is the default
        # again from the next start.
        self.fake_env()
        self.good_boots()
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.env_writes, [("/dev/vda1", {B.MOVE_VAR: "blessed"})])
        self.assertIn("Nothing is taken back", out)
        self.assertEqual(self.deleted(), [])
        rec = self.record()
        self.assertIsNotNone(rec["done"])
        self.assertNotIn("failed", rec)
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.custom)
        self.assertTrue(os.path.lexists(os.path.join(self.g, "rime-nixos.cfg")))
        # read through a read-only mount of the top level, unmounted again
        self.assertIn(("-o", "ro,subvolid=5", "/dev/nvme0n1p3", self.top), self.mounts)
        self.assertIn(["umount", self.top], self.calls)

    def test_an_unreadable_good_boots_record_is_no_good_start(self):
        self.fake_env()
        self.good_boots("{not json")
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertNotIn(("/dev/vda1", {B.MOVE_VAR: "blessed"}), self.env_writes)
        self.assertEqual(self.record()["fallback"], "fellback")
        self.assertIsNone(self.record()["done"])

    def test_a_used_nixos_is_taken_back_with_its_subvolumes_kept_when_the_count_cannot_be_blessed(self):
        # NixOS reached multi-user.target (good-boots.json) and the boot loader's count cannot be written either:
        # leaving the record moved would strand this system without updates, so the fallback takes the move back and
        # keeps what NixOS may have written (undo by hand would refuse: nixos-used).
        self.fake_env(fail="the ESP is read-only")
        self.good_boots()
        pathlib.Path(self.top, "@home/alex/notes.txt").write_text("written on NixOS\n")
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [])
        self.assertEqual(pathlib.Path(self.top, "@home/alex/notes.txt").read_text(), "written on NixOS\n")
        rec = self.record()
        self.assertEqual(rec["failed"], B.FELL_BACK_KEPT)
        self.assertEqual(rec["steps"][-1], "rolled back")
        self.assertIn("@home", rec["fallback_kept"]["subvolumes"])
        self.assertEqual(sorted(n for n, _ in rec["fallback_kept"]["why"]), ["home-changed-since-move", "nixos-used"])
        self.assertIsNone(B.record_refusal(B.start_record()), "rime update is still refused")
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertFalse(os.path.lexists(os.path.join(self.g, "rime-nixos.cfg")))
        self.assertIn("keep: ", out)
        self.assertIn("could not be set to blessed", out)

    def test_undo_by_hand_still_refuses_a_used_nixos(self):
        # the keep is the fallback's alone: `rime migrate undo --yes` keeps refusing
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "good-boots.json").write_text(json.dumps({"boots": ["2026-12-15T01:00:00Z"]}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.cmd_undo(B.argparse.Namespace(yes=True))
        self.assertEqual(rc, B.EXIT_REFUSED, out.getvalue())
        self.assertIn("REFUSED [nixos-used]", out.getvalue())
        self.assertIsNotNone(self.record()["done"])

    def test_a_cut_during_the_fallback_take_back_continues_at_the_next_boot(self):
        self.fail_delete = "@nix"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Failed):
            self.recover()
        rec = self.record()
        self.assertIsNotNone(rec["done"], "it said rolled back before it was")
        self.assertEqual(rec["fallback"], "fellback")
        self.fail_delete, self.calls = None, []
        rc, out = self.recover()   # GRUB has no fallback blocks now; boot.env still says fellback
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertIsNone(B.record_refusal(B.start_record()))
        for sub in ("@nixos", "@nix", "@home", "@pre-nixos"):
            self.assertFalse(os.path.exists(os.path.join(self.top, sub)), sub)

    def check_refusals(self, loader, esps):
        facts = {"loader_esp": {"partuuid": loader}, "esps": esps}
        saved = B.classify, B.chain_ok
        B.classify = lambda f: {"topology": "A"}
        B.chain_ok = lambda f: (True, "chain ok")
        try:
            _, refusals, _ = B.evaluate(facts)
        finally:
            B.classify, B.chain_ok = saved
        return [n for n, _ in refusals if n.startswith("fallback-")]

    def test_check_refuses_a_machine_the_fallback_cannot_be_armed_on(self):
        own = {"device": "/dev/vda1", "partuuid": "11111111-2222-3333-4444-555555555555", "dirs": ["fedora", "BOOT"]}
        win = {"device": "/dev/vda2", "partuuid": "66666666-2222-3333-4444-555555555555",
               "dirs": ["Microsoft", "fedora", "BOOT"]}
        self.assertEqual(self.check_refusals(own["partuuid"], [own, win]), [])
        self.assertEqual(self.check_refusals(None, [own]), ["fallback-unavailable"])
        self.assertEqual(self.check_refusals("77777777-2222-3333-4444-555555555555", [own]), ["fallback-unavailable"])
        self.assertEqual(self.check_refusals(win["partuuid"], [own, win]), ["fallback-windows-esp"])

    def unfinished(self, menu):
        self.rec["done"] = None
        self.rec["steps"] = self.rec["steps"][:-2]   # stopped after its boot entry, before `done`
        self.write_record()
        if not menu:
            os.unlink(os.path.join(self.g, "rime-nixos.cfg"))

    def test_an_unfinished_start_past_its_commit_point_is_rolled_back_after_a_fallback(self):
        self.unfinished(menu=True)
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        rec = self.record()
        self.assertEqual(rec["failed"], B.RECOVERED)
        self.assertEqual(rec["fallback"], "fellback")
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertFalse(os.path.lexists(os.path.join(self.g, "rime-nixos.cfg")))
        self.assertIsNone(B.record_refusal(B.start_record()))

    def test_an_unfinished_start_past_its_commit_point_stays_without_a_fallback(self):
        # M3: completed, and this start counted as any start of the old system: a pick from the menu is given back
        self.fake_env()
        for state, back in (("armed", None), ("blessed", None), ("tried1", "armed"), ("tried2", "tried1")):
            self.unfinished(menu=True)
            self.state, self.env_writes = state, []
            rc, out = self.recover()
            self.assertEqual(rc, B.EXIT_OK, (state, out))
            self.assertIsNotNone(self.record()["done"], state)
            self.assertEqual(self.deleted(), [], state)
            self.assertEqual([w[1].get(B.MOVE_VAR) for w in self.env_writes], [back] if back else [], state)
        # a count it cannot read: completed all the same, then the unit fails and tries again (never removed)
        self.unfinished(menu=True)
        self.state = None
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(B.Failed):
            self.recover()
        self.assertIsNotNone(self.record()["done"])
        self.assertEqual(self.deleted(), [])

    def test_the_include_block_alone_is_not_the_commit_point(self):
        # a cut between custom.cfg's fallback blocks and rime-nixos.cfg: GRUB sources nothing new, so it rolls back
        self.unfinished(menu=False)
        self.state = "armed"
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(pathlib.Path(self.g, "custom.cfg").read_text(), self.user + "\n" + self.SB)
        self.assertEqual(self.record()["failed"], B.RECOVERED)



class Back(Fallback):
    """H3, M4, M5 (2026-12-16) on the old side: the way back keeps everything NixOS wrote; a request from NixOS is
    honoured only once its menu is gone; cleanup deletes what a taken-back move left, never a live move's; the
    fallback reads no home at boot."""

    def cmd(self, fn, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = fn(B.argparse.Namespace(**kw))
        return rc, out.getvalue()

    def test_back_keeps_every_subvolume_and_updates_again(self):
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "good-boots.json").write_text(json.dumps({"boots": ["x"]}))   # used: undo would refuse
        rc, out = self.cmd(B.cmd_undo, yes=True, back=True)
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [])
        for sub in ("@nixos", "@nix", "@home", "@pre-nixos"):
            self.assertTrue(os.path.isdir(os.path.join(self.top, sub)), sub)
        rec = self.record()
        self.assertEqual(rec["failed"], B.BACK_KEPT)
        self.assertIsNone(B.record_refusal(rec))
        self.assertIn("rime migrate cleanup", out)
        self.assertFalse(os.path.lexists(os.path.join(self.g, "rime-nixos.cfg")))

    def test_a_request_from_nixos_is_honoured_once_its_menu_is_gone(self):
        os.makedirs(B.STATE, exist_ok=True)
        pathlib.Path(B.STATE, B.BACK_REQUEST).write_text("{}")
        self.state = "blessed"
        B.menu_gone, saved = (lambda: False), B.menu_gone
        self.addCleanup(setattr, B, "menu_gone", saved)
        rc, out = self.recover()        # the way back stopped before its commit: nothing taken back
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertIsNotNone(self.record()["done"])
        B.menu_gone = lambda: True
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        rec = self.record()
        self.assertEqual(rec["failed"], B.BACK_KEPT)
        self.assertEqual(self.deleted(), [])
        self.assertFalse(os.path.lexists(os.path.join(B.STATE, B.BACK_REQUEST)), "answered once")
        # from the recover unit the timers are queued, never waited for: it is ordered before them, and a waiting
        # start left it activating until its timeout (a KVM guest, 2026-12-16)
        self.assertIn(["systemctl", "start", "--no-block", "rime-update-check.timer"], self.calls)
        self.assertNotIn(["systemctl", "start", "rime-update-check.timer"], self.calls)

    def test_the_fallback_reads_no_home_at_boot(self):
        B.newest_change = lambda *a: self.fail("the fallback walked @home at boot")
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(sorted(self.deleted()), sorted(self.SUBS))   # nobody logged in: deleted as before

    def test_the_fallback_keeps_a_home_someone_logged_in_to(self):
        B.newest_change = lambda *a: self.fail("the fallback walked @home at boot")
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "first-login.json").write_text("{}")
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [], "someone logged in on NixOS: kept")
        self.assertIn("home-changed-since-move", json.dumps(self.record()["fallback_kept"]))

    def test_the_fallback_keeps_a_home_someone_used_on_a_text_console(self):
        # a login on a text console (or ssh) is recorded at once as any-login.json, before rime-migrate-good-boot may
        # have counted the start: a power-off then must not cost the home
        B.newest_change = lambda *a: self.fail("the fallback walked @home at boot")
        nb = os.path.join(self.top, "@nixos/var/lib/rime/nixos-bridge")
        os.makedirs(nb)
        pathlib.Path(nb, "any-login.json").write_text('{"service": "login"}')
        rc, out = self.recover()
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [], "someone logged in on NixOS: kept")
        self.assertIn("any-login.json", json.dumps(self.record()["fallback_kept"]))

    def test_cleanup_deletes_what_a_taken_back_move_left_and_nothing_of_a_live_one(self):
        with self.assertRaises(B.Refused) as e:
            self.cmd(B.cmd_cleanup, yes=True)        # the move is done and stands
        self.assertEqual(e.exception.name, "move-not-taken-back")
        self.assertEqual(self.deleted(), [])
        self.cmd(B.cmd_undo, yes=True, back=True)
        rc, out = self.cmd(B.cmd_cleanup, yes=False)
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(self.deleted(), [], "a plan deletes nothing")
        rc, out = self.cmd(B.cmd_cleanup, yes=True)
        self.assertEqual(rc, B.EXIT_OK, out)
        self.assertEqual(sorted(self.deleted()), sorted(self.SUBS))
        self.assertIn("cleaned", self.record())
        self.fail_delete = None
        rc, out = self.cmd(B.cmd_cleanup, yes=True)
        self.assertIn("nothing to do", out)

    def test_cleanup_says_so_when_a_delete_did_not_take(self):
        self.cmd(B.cmd_undo, yes=True, back=True)
        self.fail_delete = "@nix"
        with self.assertRaises(B.Failed):
            self.cmd(B.cmd_cleanup, yes=True)
        self.assertNotIn("cleaned", self.record())



for _n in [n for n in dir(Fallback) if n.startswith("test_") and n not in Back.__dict__]:
    setattr(Back, _n, None)   # Back reuses Fallback's machine, not its tests (they run once, in Fallback)


def der(tag, content):
    n = len(content)
    if n < 0x80:
        return bytes([tag, n]) + content
    k = (n.bit_length() + 7) // 8
    return bytes([tag, 0x80 | k]) + n.to_bytes(k, "big") + content


def oid(dotted):
    a = [int(x) for x in dotted.split(".")]
    out = bytes([40 * a[0] + a[1]])
    for v in a[2:]:
        enc = [v & 0x7F]
        v >>= 7
        while v:
            enc.insert(0, 0x80 | (v & 0x7F))
            v >>= 7
        out += bytes(enc)
    return der(0x06, out)


def der_split(b):
    """[(tag, whole element)] of the DER elements in B."""
    out, i = [], 0
    while i < len(b):
        n, j = b[i + 1], i + 2
        if n & 0x80:
            k = n & 0x7F
            n, j = int.from_bytes(b[j:j + k], "big"), j + k
        out.append((b[i], b[i:j + n], b[j:j + n]))
        i = j + n
    return out


def make_pe(body=b"\x90" * 300):
    """A minimal PE32+ image: headers padded to 0x200, one section with BODY."""
    sec = body + b"\0" * (-len(body) % 0x200)
    h = bytearray(0x200)
    h[0:2] = b"MZ"
    struct.pack_into("<I", h, 0x3C, 0x40)
    h[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", h, 0x44, 0x8664, 1, 0, 0, 0, 240, 0x22)
    opt = 0x58
    struct.pack_into("<H", h, opt, 0x20B)
    struct.pack_into("<I", h, opt + 60, 0x200)        # SizeOfHeaders
    struct.pack_into("<I", h, opt + 64, 0x1234)       # CheckSum (not hashed)
    struct.pack_into("<I", h, opt + 108, 16)          # NumberOfRvaAndSizes
    s = opt + 240
    h[s:s + 5] = b".text"
    struct.pack_into("<II", h, s + 16, len(sec), 0x200)
    return bytes(h) + sec


class Openssl:
    def __init__(self, d, name):
        self.key, self.pem, self.der = (os.path.join(d, f"{name}.{x}") for x in ("key", "pem", "der"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", self.key, "-out",
                        self.pem, "-subj", f"/CN={name}", "-days", "2"], check=True, capture_output=True)
        subprocess.run(["openssl", "x509", "-in", self.pem, "-outform", "DER", "-out", self.der], check=True)

    def sign(self, data):
        return subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key], input=data, check=True,
                              capture_output=True).stdout


def sign_pe(data, signer, digest=None):
    """DATA with an Authenticode signature by SIGNER appended (PKCS#7 v1.5 SignedData over SpcIndirectDataContent, as
    sbsign makes it). DIGEST: the image digest the signature names (default: B's hash of the padded image)."""
    data = data + b"\0" * (-len(data) % 8)
    digest = digest or B.authenticode_parts(data)[0]
    sha256 = der(0x30, oid("2.16.840.1.101.3.4.2.1") + der(0x05, b""))
    idc = der(0x30, der(0x30, oid("1.3.6.1.4.1.311.2.1.15") + der(0x30, der(0x03, b"\0")))
              + der(0x30, sha256 + der(0x04, digest)))
    idc_value = der_split(idc)[0][2]
    attrs = sorted([der(0x30, oid("1.2.840.113549.1.9.3") + der(0x31, oid("1.3.6.1.4.1.311.2.1.4"))),
                    der(0x30, oid("1.2.840.113549.1.9.4") + der(0x31, der(0x04, hashlib.sha256(idc_value).digest())))])
    sig = signer.sign(der(0x31, b"".join(attrs)))
    cert = open(signer.der, "rb").read()
    tbs = der_split(der_split(der_split(cert)[0][2])[0][2])   # version, serial, sigalg, issuer, ...
    serial, issuer = tbs[1][1], tbs[3][1]
    si = der(0x30, der(0x02, b"\x01") + der(0x30, issuer + serial) + sha256 + der(0xA0, b"".join(attrs))
             + der(0x30, oid("1.2.840.113549.1.1.1") + der(0x05, b"")) + der(0x04, sig))
    sd = der(0x30, der(0x02, b"\x01") + der(0x31, sha256)
             + der(0x30, oid("1.3.6.1.4.1.311.2.1.4") + der(0xA0, idc)) + der(0xA0, cert) + der(0x31, si))
    p7 = der(0x30, oid("1.2.840.113549.1.7.2") + der(0xA0, sd))
    wc = struct.pack("<IHH", 8 + len(p7), 0x0200, 0x0002) + p7
    wc += b"\0" * (-len(wc) % 8)
    out = bytearray(data)
    struct.pack_into("<II", out, 0x58 + 112 + 4 * 8, len(data), len(wc))
    return bytes(out) + wc


@unittest.skipUnless(shutil.which("openssl"), "openssl is what verifies the signature, here and on the machine")
class SecureBootSignature(unittest.TestCase):
    """B5: start refuses a payload whose kernel the Rime MOK did not sign, before /boot is written and again on every
    kernel the menu file names. The image hash, the digest in the signature and the PKCS#7 signature are each checked:
    a valid signature over another image, or by another key, is refused like none."""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.mok, cls.other = Openssl(cls.d, "rime-mok"), Openssl(cls.d, "someone-else")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def check(self, data):
        p = os.path.join(self.d, "kernel.efi")
        pathlib.Path(p).write_bytes(data)
        return B.verify_secureboot(p, self.mok.der)

    def refused(self, data, why):
        with self.assertRaises(B.Refused) as e:
            self.check(data)
        self.assertEqual(e.exception.name, "payload-kernel-signature")
        self.assertIn(why, str(e.exception))

    def test_a_kernel_signed_by_the_rime_mok_passes(self):
        got = self.check(sign_pe(make_pe(), self.mok))
        self.assertEqual(got["signature"], 0)

    def test_an_unsigned_kernel_is_refused(self):
        self.refused(make_pe(), "carries no Secure Boot signature")

    def test_a_kernel_signed_by_another_key_is_refused(self):
        self.refused(sign_pe(make_pe(), self.other), "not signed by the Rime MOK")

    def test_a_kernel_changed_after_signing_is_refused(self):
        data = bytearray(sign_pe(make_pe(), self.mok))
        data[0x200 + 7] ^= 1    # one byte of the section
        self.refused(bytes(data), "it signs another image")

    def test_a_signature_naming_another_image_is_refused(self):
        self.refused(sign_pe(make_pe(), self.mok, digest=b"\x11" * 32), "it signs another image")

    def test_the_checksum_is_not_part_of_the_image_hash(self):
        data = bytearray(sign_pe(make_pe(), self.mok))
        struct.pack_into("<I", data, 0x58 + 64, 0xDEADBEEF)
        self.assertEqual(self.check(bytes(data))["signature"], 0)

    def test_a_second_signature_by_the_rime_mok_is_found(self):
        # sbsign --detached + sbattach: a kernel may carry its distribution's signature and Rime's
        first = sign_pe(make_pe(), self.other)
        p7 = sign_pe(make_pe(), self.mok)
        off, size = struct.unpack_from("<II", p7, 0x58 + 112 + 32)
        data = bytearray(first)
        o2, s2 = struct.unpack_from("<II", data, 0x58 + 112 + 32)
        struct.pack_into("<II", data, 0x58 + 112 + 32, o2, s2 + size)
        self.assertEqual(self.check(bytes(data) + p7[off:off + size])["signature"], 1)

    def test_a_missing_certificate_refuses(self):
        p = os.path.join(self.d, "k2.efi")
        pathlib.Path(p).write_bytes(sign_pe(make_pe(), self.mok))
        with self.assertRaises(B.Refused) as e:
            B.verify_secureboot(p, os.path.join(self.d, "absent.der"))
        self.assertIn("cannot be read", str(e.exception))

    def test_the_menu_kernels_are_the_ones_under_rime_nixos(self):
        b = os.path.join(self.d, "boot")
        os.makedirs(os.path.join(b, "grub2"), exist_ok=True)
        pathlib.Path(b, "grub2/rime-nixos.cfg").write_text(
            "menuentry 'Rime' {\n  linux /boot/rime/nixos/a-bzImage.efi init=/x\n  initrd /boot/rime/nixos/i\n}\n"
            "menuentry 'Rime 2' {\n  linux /rime/nixos/b-bzImage.efi\n}\n")
        self.assertEqual(B.menu_kernels(b), [os.path.join(b, "rime/nixos/a-bzImage.efi"),
                                             os.path.join(b, "rime/nixos/b-bzImage.efi")])
        pathlib.Path(b, "grub2/rime-nixos.cfg").write_text("menuentry 'x' {\n  linux /EFI/evil.efi\n}\n")
        with self.assertRaises(B.Refused):
            B.menu_kernels(b)

    def test_the_toplevel_kernel_link_resolves_inside_the_target(self):
        t = os.path.join(self.d, "target")
        store = os.path.join(t, "nix/store")
        os.makedirs(os.path.join(store, "k-linux"), exist_ok=True)
        os.makedirs(os.path.join(store, "s-system"), exist_ok=True)
        pathlib.Path(store, "k-linux/bzImage.efi").write_bytes(b"k")
        if not os.path.lexists(os.path.join(store, "s-system/kernel")):
            os.symlink("/nix/store/k-linux/bzImage.efi", os.path.join(store, "s-system/kernel"))
        self.assertEqual(B.in_root(t, "/nix/store/s-system/kernel"), os.path.join(store, "k-linux/bzImage.efi"))

    def test_start_checks_the_kernel_before_boot_and_every_menu_kernel_after(self):
        # the order inside start: the toplevel's kernel right after the closure, the menu's after the switch
        src = open(PROG).read()
        a = src.index('state["kernel_signature"] = verify_secureboot(')
        self.assertLess(src.index('installed_boot_from_build(t, man["toplevel"])'), a)
        self.assertLess(a, src.index('step("carry /etc (rime-hostlayer)")'))
        b = src.index('state["boot_kernels"] = [verify_secureboot(k) for k in menu_kernels(bdir)]')
        self.assertLess(src.index('"/nix/var/nix/profiles/system/bin/switch-to-configuration", "boot"'), b)
        self.assertLess(b, src.index('step("fsck gate after")'))


if __name__ == "__main__":
    unittest.main()
