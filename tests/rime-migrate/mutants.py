"""Mutation check for rime-migrate (the bridge): each mutant breaks one promise the unit suite holds, and the suite
must notice. These are the B1 fallback, B5 kernel signature, D1-D4 /var carry and recover mutants first run by hand
(2026-12-14/15); the sed mutants CI runs in the nix check are in nix/tests/bridge.nix.

Run: python3 -I tests/rime-migrate/mutants.py   (exit 1 when a mutant survives or no longer applies)
tests/test-rime-migrate.sh runs it after the suite itself is green.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "..", "files", "system", "libexec", "rime-migrate")

MUTANTS = [
    # round 5 review (2026-12-19): an unreadable SecureBoot variable, a malformed list and the read paths
    ("an unreadable SecureBoot variable skips the key check",
     "        sb, out[\"secure_boot_error\"] = None, f\"{os.path.join(EFIVARS, 'SecureBoot-' + EFI_GLOBAL)}: {e}\"\n",
     "        sb = None\n"),
    ("an empty SecureBoot variable reads as no Secure Boot",
     "    if sb is not None and len(sb) < 1:\n",
     "    if False:\n"),
    ("secureboot-unreadable never refused",
     "    if nv.get(\"secure_boot_error\"):\n",
     "    if False:\n"),
    ("a signature size of zero parsed",
     "if body < 0 or i + lsize > len(data) or ssize <= 16 or body % ssize:",
     "if body < 0 or i + lsize > len(data) or (body and (ssize <= 16 or body % ssize)):"),
    ("the efivars path taken from the environment",
     "EFIVARS = \"/sys/firmware/efi/efivars\"",
     "EFIVARS = os.environ.get(\"RIME_MIGRATE_EFIVARS\", \"/sys/firmware/efi/efivars\")"),
    ("absent and unreadable read the same",
     "        why = (\"this computer's MokListRT and db were read, and the key is in neither\" if nv.get(\"rime_key\") == \"absent\"\n",
     "        why = (\"this computer's MokListRT and db were read, and the key is in neither\" if True\n"),
    # 2026-12-19: Secure Boot on and the Rime key trusted by neither MokListRT nor db is refused before any write
    ("Secure Boot key refusal removed",
     "    if nv.get(\"secure_boot\") is True and nv.get(\"rime_key\") != \"enrolled\":\n",
     "    if False:\n"),
    ("an unreadable key list is trusted",
     "nv.get(\"rime_key\") != \"enrolled\":",
     "nv.get(\"rime_key\") == \"absent\":"),
    ("db not read",
     "        lists = [mok_list(), efivar_of(\"db\", DB_GUID)]\n",
     "        lists = [mok_list(), None]\n"),
    ("numbered MokListRT continuations ignored",
     "        v = efivar_of(\"MokListRT\" + (str(len(parts)) if parts else \"\"), SHIM_GUID)\n",
     "        v = None if parts else efivar_of(\"MokListRT\", SHIM_GUID)\n"),
    ("the config table ignored",
     "    if os.path.exists(p):\n        with open(p, \"rb\") as f:\n            return f.read()\n",
     ""),
    ("way back from recover waits for the timers",
     "return cmd_undo(argparse.Namespace(yes=True, back=True, from_recover=True))",
     "return cmd_undo(argparse.Namespace(yes=True, back=True))"),
    ("take-back ignores a login on a text console",
     'NIXOS_LOGIN_MARKERS = ("first-login.json", "any-login.json")',
     'NIXOS_LOGIN_MARKERS = ("first-login.json",)'),
    ("payload without the move's NixOS units accepted",
     "        move_units_present(os.path.join(tmp, \"system\"))\n",
     ""),
    ("one move unit not required",
     "MOVE_UNITS = (\"rime-migrate-good-boot.service\", \"rime-migrate-resync.service\", \"rime-migrate-first-login.service\")",
     "MOVE_UNITS = (\"rime-migrate-good-boot.service\", \"rime-migrate-resync.service\")"),
    ("B1 M1 start does not arm boot.env",
     "        boot_env_set(esp, {MOVE_VAR: \"armed\", \"rime_boot_ok\": \"0\"})\n",
     ""),
    ("B1 M2 include block alone is the commit point",
     "or (block and \"fallback\" not in rec)",
     "or bool(block)"),
    ("B1 M3 fallback undo waits for the timers",
     "bad = start_old_timers(rec, block=not getattr(a, \"from_recover\", False))",
     "bad = start_old_timers(rec)"),
    ("B1 M4 containment counts boot.env",
     "if k.lower() != \"efi/rime/boot.env\"",
     "if True"),
    ("B1 M5 custom_outside_block keeps the fallback blocks",
     "    text = re.sub(r\"### BEGIN rime-migrate-fallback(-apply)? ###",
     "    text = text or re.sub(r\"### BEGIN rime-migrate-fallback(-apply)? ###"),
    ("B1 M6 fallback keeps nothing",
     "KEEP_ON_FALLBACK = (\"nixos-used\"",
     "KEEP_ON_FALLBACK = () and (\"nixos-used\""),
    ("B1 M7 check allows a Windows loader ESP",
     "            elif is_windows_esp(esp):\n",
     "            elif False:\n"),
    ("B1 M9 undo leaves the fallback blocks",
     "    fb = old is not None and without_fallback_blocks(old) != old\n",
     "    fb = False\n"),
    ("B1 M10 custom.cfg without the apply block",
     "return base + sep + FALLBACK_BLOCK + INCLUDE_BLOCK + FALLBACK_APPLY_BLOCK",
     "return base + sep + FALLBACK_BLOCK + INCLUDE_BLOCK"),
    ("B1 M8 recover ignores fellback",
     "    fell = fstate == \"fellback\"\n",
     "    fell = False\n"),
    ("B1 M11 recover ignores NixOS's good boots",
     "        boots = nixos_good_boots()",
     "        boots = []"),
    ("B5-M1 the digest in the signature is not compared",
     "            if signed != digest:\n",
     "            if False:\n"),
    ("B5-M2 openssl's answer is ignored",
     "            if r.returncode == 0:\n                return",
     "            if True:\n                return"),
    ("B5-M3 sections are not hashed",
     "        h.update(data[ptr:ptr + size])\n",
     "        pass\n"),
    ("B5-M4 any signer is trusted",
     "\"-CAfile\", ca, \"-partial_chain\"",
     "\"-noverify\", \"-CAfile\", ca, \"-partial_chain\""),
    ("B5-M5 no check before /boot",
     "        state[\"kernel_signature\"] = verify_secureboot(in_root(t, man[\"toplevel\"] + \"/kernel\"))\n",
     "        state[\"kernel_signature\"] = {\"sha256\": \"\"}\n"),
    ("B5-M6 no check of the menu kernels",
     "        state[\"boot_kernels\"] = [verify_secureboot(k) for k in menu_kernels(bdir)]\n",
     "        state[\"boot_kernels\"] = []\n"),
    ("B5-M7 an unsigned image passes",
     "    if not sigs:\n        raise Refused",
     "    if not sigs:\n        return {}\n        raise Refused"),
    ("D-M1 libvirt not in the carry list",
     "    (\"lib/libvirt\", \"libvirt virtual machines and their disk images\"),\n",
     ""),
    ("D-M2 nested subvolumes ignored",
     "        nested = nested_mounts(src)\n",
     "        nested = []\n"),
    ("D-M3 left-behind entries not listed",
     "        (out[\"old_system\"] if n in VAR_OLD_SYSTEM else out[\"left_behind\"]).append(\"/var/lib/\" + n)",
     "        pass"),
    ("D-M4 space plan ignores the carried trees",
     "    trees = [home, fp] + list((facts.get(\"var_carry\") or {}).values())",
     "    trees = [home, fp]"),
    ("D-M5 report not written",
     "        os.replace(rp + \".tmp\", rp)\n",
     "        os.unlink(rp + \".tmp\")\n"),
    ("D-M6 a failed copy is kept",
     "            shutil.rmtree(dst, ignore_errors=True)\n            out[\"carried\"][rel] = f\"not carried: {e}\"",
     "            out[\"carried\"][rel] = f\"not carried: {e}\""),
    ("D-M7 packages not named",
     "    out[\"packages\"] = [ln.strip() for ln",
     "    out[\"packages\"] = [] and [ln.strip() for ln"),
    ("D-M8 report root-only",
     "        os.chmod(rp + \".tmp\", 0o644)\n",
     "        os.chmod(rp + \".tmp\", 0o600)\n"),
    ("D-M9 nested_mounts sees nothing",
     "            if stat.S_ISDIR(st.st_mode) and st.st_dev != dev:\n",
     "            if False:\n"),
    ("B1 M12 no take-back when the count cannot be set to blessed",
     "                      f\"not be set to blessed ({e}): taking the move back as a fallback does\", flush=True)\n",
     "                      f\"not be set to blessed ({e}): taking the move back as a fallback does\", flush=True)\n                return EXIT_OK\n"),
    ("recover: timers start before rolled back",
     "        unmask_old_side(rec, start_timers=False)\n        if len(rec[\"old_side_left\"]) > left:\n            save()\n            raise Failed(\"the old side's units were not all restored: \" + \"; \".join(rec[\"old_side_left\"][left:]))\n        rec[\"failed\"] = RECOVERED",
     "        unmask_old_side(rec, start_timers=True)\n        if len(rec[\"old_side_left\"]) > left:\n            save()\n            raise Failed(\"the old side's units were not all restored: \" + \"; \".join(rec[\"old_side_left\"][left:]))\n        rec[\"failed\"] = RECOVERED"),
    ("recover: no lock",
     "    lock = start_lock()  # a start that is RUNNING",
     "    lock = open(os.devnull)  # a start that is RUNNING"),
    ("recover: record not marked failed",
     "        rec[\"failed\"] = RECOVERED\n",
     ""),
    ("recover: boot hook leftovers kept",
     "        rec[\"recover_boot\"] = undo_boot_hook(bdir)\n",
     "        rec[\"recover_boot\"] = []\n"),
    ("recover: restore point first",
     "        for p in targets:\n            run([\"btrfs\", \"subvolume\", \"delete\", \"--commit-after\", os.path.join(top, p)])   # as in cmd_undo\n        rec[\"recover_deleted\"]",
     "        for p in reversed(targets):\n            run([\"btrfs\", \"subvolume\", \"delete\", \"--commit-after\", os.path.join(top, p)])   # as in cmd_undo\n        rec[\"recover_deleted\"]"),
    ("recover: rolled back read as unfinished",
     "    if \"failed\" in rec and steps and steps[-1] == \"rolled back\":\n        print(\"recover: the last start rolled itself back",
     "    if False:\n        print(\"recover: the last start rolled itself back"),
    ("recover: label not restored",
     "        if label_back is not None:\n            run([\"btrfs\", \"filesystem\", \"label\", top, label_back])\n            run([\"btrfs\", \"filesystem\", \"sync\", top])\n        left = len(",
     "        left = len("),
]


def main():
    with open(PROG, encoding="utf-8") as f:
        original = f.read()
    survived = 0
    for name, old, new in MUTANTS:
        if original.count(old) != 1:
            print(f"STALE    {name}: the text to mutate is not in the program exactly once")
            survived += 1
            continue
        with tempfile.NamedTemporaryFile("w", suffix="-rime-migrate", delete=False) as m:
            m.write(original.replace(old, new))
        try:
            env = dict(os.environ, RIME_MIGRATE=m.name, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", HERE, "-p", "test_*.py"],
                               env=env, capture_output=True, text=True, check=False)
        finally:
            os.unlink(m.name)
        if r.returncode == 0:
            print(f"SURVIVED {name}")
            survived += 1
        else:
            print(f"killed   {name}")
    print(f"{len(MUTANTS) - survived}/{len(MUTANTS)} mutants killed")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
