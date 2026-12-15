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
