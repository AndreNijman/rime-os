"""Mutation check for rime-nixos-move: each mutant breaks one promise the unit suite holds, and the suite must notice.

Run: python3 -I tests/rime-nixos-move/mutants.py   (exit 1 when a mutant survives or no longer applies)
tests/test-rime-migrate.sh runs it after the suite itself is green.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROG = os.path.join(HERE, "..", "..", "files", "system", "libexec", "rime-nixos-move")
SUITE = os.path.join(HERE, "test_nixos_move.py")

MUTANTS = [
    ("a start still running is not waited for",
     "        wait_for_running_start()   # its record, read next, then says what it did\n",
     ""),
    ("a launch beside a running start is recorded as failed",
     "        if r.returncode != 0 and wait_for_running_start():\n",
     "        if False:\n"),
    ("a running start reads as not running",
     "    if start_unit_state() not in RUNNING_STATES:\n        return False\n",
     "    return False\n"),
    # first run by hand (2026-12-14): the gate, the download and the run's own checks
    ("gate: truthy instead of True",
     "    if on is not True:\n",
     "    if not on:\n"),
    ("gate: a tag accepted",
     "r\"@(?P<digest>sha256:[0-9a-f]{64})$\")",
     "r\"[@:](?P<digest>(sha256:)?[0-9a-z]+)$\")"),
    ("no battery check",
     "        if on_battery():\n",
     "        if False:\n"),
    ("download not counted in space",
     "    need = int(space.get(\"data_need\", 0)) + int(download_bytes) + SPACE_MARGIN",
     "    need = int(space.get(\"data_need\", 0)) + SPACE_MARGIN"),
    ("failed start retried",
     "        if att.get(\"payload\") == ref and att.get(\"result\") == \"failed\":\n            say(",
     "        if False:\n            say("),
    # round 5 review (2026-12-19): the check that keeps the shipped gate off accepts an off gate with a serial, and
    # nothing that can turn a machine on
    ("shippable off: a payload accepted",
     "    if data.get(\"payload\", None) != \"\":\n",
     "    if False:\n"),
    ("shippable off: a listed machine accepted",
     "    if \"machines\" in data and data[\"machines\"] != []:\n",
     "    if False:\n"),
    ("shippable off: a falsy automatic accepted",
     "    if data.get(\"automatic\", None) is not False:\n",
     "    if data.get(\"automatic\", None):\n"),
    ("shippable off: any key accepted",
     "    extra = set(data) - SHIPPABLE_OFF_KEYS\n",
     "    extra = set()\n"),
    ("shippable off: an invalid serial accepted",
     "    if \"serial\" in data and not valid_serial(data[\"serial\"]):\n",
     "    if False:\n"),
    ("shippable off: a serial refused",
     "SHIPPABLE_OFF_KEYS = {\"automatic\", \"payload\", \"serial\", \"machines\"}",
     "SHIPPABLE_OFF_KEYS = {\"automatic\", \"payload\", \"machines\"}"),
    # round 5 (2026-12-19): the one-machine path is the fleet's own path; being listed never skips a payload check
    ("a listed machine skips the payload reference check",
     "    if not isinstance(ref, str) or not REF_RE.match(ref):\n",
     "    if \"machines\" not in data and (not isinstance(ref, str) or not REF_RE.match(ref)):\n"),
    ("the check with the downloaded payload (its signature) ignored",
     "        refusals, _ = bridge_check([\"--payload\", DOWNLOAD])\n        if refusals:\n",
     "        refusals, _ = bridge_check([\"--payload\", DOWNLOAD])\n        if False:\n"),
    ("manifest digest unchecked",
     "if len(raw) > MANIFEST_MAX or \"sha256:\" + hashlib.sha256(raw).hexdigest() != self.digest:",
     "if len(raw) > MANIFEST_MAX:"),
    ("token sent to the blob store",
     "            status, hdrs, resp = http(loc, {\"Range\": f\"bytes={have}-\"} if have else {})",
     "            status, hdrs, resp = http(loc, dict({\"Range\": f\"bytes={have}-\"} if have else {}, Authorization=f\"Bearer {self.token}\"))"),
    ("unexpected file title accepted",
     "            if title not in PAYLOAD_FILES or not",
     "            if not"),
    ("started record not left to guard",
     "        if rec is not None and not rolled_back(rec):\n            return EXIT_OFF   #",
     "        if False:\n            return EXIT_OFF   #"),
    ("blob digest unchecked",
     "                if sha256_at(part, dfd) != f[\"digest\"]:",
     "                if False:"),
    ("no resume",
     "            have = own_size(part, dfd) or 0\n",
     "            have = 0\n"),
    ("check refusals ignored",
     "        refusals, space = bridge_check()\n        if refusals:\n",
     "        refusals, space = bridge_check()\n        if False:\n"),
    # M7 (2026-12-16): the start runs as its own unit, so a closed terminal does not take it down
    ("the start runs in the caller's session",
     "        r = subprocess.run([*START_UNIT, BRIDGE,",
     "        r = subprocess.run([BRIDGE,"),
    ("the stop signal reaches the command the start is running",
     '"-p", "KillMode=mixed", ',
     ""),
    # M6 (2026-12-16): bootc that cannot answer must defer the move, never read as "nothing newer"
    ("an unparseable bootc status lets the move run",
     '        return Stop("bootc-unanswered", f"`bootc status --json` did not describe this system (exit {r.returncode})")',
     "        return None"),
    ("a failed `bootc upgrade --check` lets the move run",
     "    if chk.returncode != 0:\n",
     "    if False:\n"),
    ("a local image origin moves",
     '    if transport != "registry":\n        return f',
     "    if False:\n        return f"),
    ("a digest-pinned origin moves",
     '    if "@" in image:',
     "    if False:"),
    ("an older gate turns the move back on",
     "    if serial < floor:",
     "    if False:"),
    ("a boot of a newer image records no serial",
     "        record_serial()\n        return 0",
     "        return 0"),
    ("the highest serial read is never recorded",
     "    record_serial()\n    on, ref, why",
     "    on, ref, why"),
    ("an on gate needs no serial",
     '    serial = data.get("serial", 0 if on is not True else None)',
     '    serial = data.get("serial", 0)'),
    # H1 (2026-12-16): the download directory and its files cannot be prepared by another user
    ("the download goes back to /var/tmp",
     'DOWNLOAD = "/var/lib/rime/nixos-move/download"',
     'DOWNLOAD = "/var/tmp/rime-nixos-move"'),
    ("any existing download directory is used",
     "    if not stat.S_ISDIR(st.st_mode) or st.st_uid != DOWNLOAD_OWNER or st.st_mode & 0o077:",
     "    if False:"),
    ("the part file is opened through a link",
     "        fd = own_file(os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd), name)",
     "        fd = own_file(os.open(name, os.O_RDWR | os.O_CLOEXEC, dir_fd=dfd), name)"),
    ("a finished file that is a link is trusted",
     "    if not stat.S_ISREG(st.st_mode) or st.st_uid != DOWNLOAD_OWNER:\n        raise unsafe",
     "    if False:\n        raise unsafe"),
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
        with tempfile.NamedTemporaryFile("w", suffix="-rime-nixos-move", delete=False) as m:
            m.write(original.replace(old, new))
        try:
            env = dict(os.environ, RIME_NIXOS_MOVE_PROG=m.name, PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, "-I", SUITE], env=env, capture_output=True, text=True, check=False)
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
