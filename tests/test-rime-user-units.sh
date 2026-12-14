#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-user-units.sh — no Rime user unit runs for a system account.
#
#  Every Rime user unit is enabled globally, so it starts in EVERY user
#  manager, including the greeter account's (a system uid) and root's. Measured
#  on two laptops over 21 days: rime-crash-notice failed 112 times in the
#  greeter's manager (no notification server there), and rime-agentd listened
#  on /run/user/<greeter uid> and /run/user/0. Only rime-remoted carried
#  `ConditionUser=!@system`.
#
#  Checks, statically (the setting is the whole change):
#    1. every unit Containerfile.base copies into /usr/lib/systemd/user/ from
#       files/system/units/ has `ConditionUser=!@system` in its [Unit] section,
#       found by reading the COPY lines, so a new unit is covered without
#       editing this file;
#    2. every Rime user unit the NixOS modules define in full
#       (systemd.user.{services,timers,paths}.rime-* with a description) sets
#       unitConfig ConditionUser = "!@system"; one that only adds to a packaged
#       unit (rime-remoted) must have it in the packaged file instead;
#    3. bluez's mpris-proxy user unit, which once held a shutdown for 45 s,
#       gets TimeoutStopSec=5s on bootc (a drop-in) and on NixOS.
#
#  The allowlist is explicit and every entry says why. rime-agentd also runs
#  for root (`rime agent enable` as root is a documented opt-in), so it carries
#  `ConditionUser=|0` + `ConditionUser=|!@system` instead: root, or a person.
#
#  RIME_REPO_UNDER_TEST=<dir> runs the same checks against another tree (how
#  the mutants were checked).
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

REPO="${RIME_REPO_UNDER_TEST:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

python3 -I - "$REPO" <<'PY'
import os, re, sys

repo = sys.argv[1]
passed = failed = 0
def ok(m):
    global passed; passed += 1; print(f"PASS  {m}")
def bad(m):
    global failed; failed += 1; print(f"FAIL  {m}")

# name -> why it may run for a system account.
ALLOW = {
    # Not enabled anywhere: rime-session-activate starts it from a compositor
    # session (session.lua, the labwc autostart) and it only binds
    # graphical-session.target, which the login screen's own session setup
    # decides. Gating it would change the greeter, not stop a Rime program.
    "rime-session.target":
        "started by rime-session-activate, not by enablement",
}

COND = "ConditionUser=!@system"

# name -> why root may run it. These carry `ConditionUser=|0` and
# `ConditionUser=|!@system` (root, or not a system account) instead.
ROOT_OK = {
    # `rime agent enable` run as root lingers root and enables it there
    # (rimed/rime/src/agent.rs, enable_root): a documented opt-in.
    "rime-agentd.service": "rime agent enable supports root",
}
ROOT_CONDS = ("ConditionUser=|0", "ConditionUser=|!@system")

def unit_section(text):
    out, on = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            on = (s == "[Unit]")
            continue
        if on:
            out.append(s)
    return out

# ── 1. the bootc image's user units, read from Containerfile.base ─────────────
cf = open(os.path.join(repo, "Containerfile.base")).read()
joined = re.sub(r"\\\n", " ", cf)
found = []
for line in joined.splitlines():
    toks = line.split()
    if not toks or toks[0] != "COPY":
        continue
    args = [t for t in toks[1:] if not t.startswith("--")]
    if len(args) < 2:
        continue
    *srcs, dest = args
    if not dest.startswith("/usr/lib/systemd/user"):
        continue
    if any(part.endswith(".d") for part in dest.split("/")):
        continue  # a drop-in for somebody else's unit (section 3)
    for src in srcs:
        if not src.startswith("files/system/units/"):
            continue
        name = os.path.basename(src) if dest.endswith("/") else os.path.basename(dest)
        found.append((name, src))

if len(found) >= 15:
    ok(f"Containerfile.base copies {len(found)} user units from files/system/units/")
else:
    bad(f"only {len(found)} user units found in Containerfile.base: the parser is broken")

for name, src in sorted(set(found)):
    path = os.path.join(repo, src)
    if not os.path.isfile(path):
        bad(f"{name}: {src} is not in the repo")
        continue
    sec_lines = unit_section(open(path).read())
    has = COND in sec_lines
    if name in ALLOW:
        ok(f"{name}: allowed ({ALLOW[name]})")
    elif name in ROOT_OK:
        conds = [l for l in sec_lines if l.startswith("ConditionUser=")]
        if sorted(conds) == sorted(ROOT_CONDS):
            ok(f"{name}: root or not a system account ({ROOT_OK[name]})")
        else:
            bad(f"{name}: wants exactly {' and '.join(ROOT_CONDS)}, has {conds}")
    elif has:
        ok(f"{name}: {COND}")
    else:
        bad(f"{name}: no {COND} in [Unit] ({src})")

for name in ALLOW:
    if name not in {n for n, _ in found}:
        bad(f"allowlist names {name}, which the image no longer ships: remove it")

# ── 2. the NixOS modules' user units ──────────────────────────────────────────
nixdir = os.path.join(repo, "nix", "modules")
head = re.compile(r"systemd\.user\.(services|timers|paths|sockets)\.(rime-[A-Za-z0-9@_-]+)\s*=")
ext = {"services": "service", "timers": "timer", "paths": "path", "sockets": "socket"}
nix_seen = 0
for fn in sorted(os.listdir(nixdir)):
    if not fn.endswith(".nix"):
        continue
    text = open(os.path.join(nixdir, fn)).read()
    for m in head.finditer(text):
        kind, name = m.group(1), m.group(2)
        unit = f"{name}.{ext[kind]}"
        brace = text.find("{", m.end())
        semi = text.find(";", m.end())
        if brace < 0 or (0 <= semi < brace):
            continue  # a single attribute (`.wantedBy = …;`), not a definition
        depth, i = 0, brace
        while i < len(text):
            if text[i] == "{": depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0: break
            i += 1
        body = text[brace:i + 1]
        nix_seen += 1
        has = re.search(r'ConditionUser\s*=\s*"!@system"', body) is not None
        if unit in ALLOW:
            ok(f"nix {fn}: {unit}: allowed ({ALLOW[unit]})")
        elif "description" in body:
            (ok if has else bad)(f"nix {fn}: {unit}: defined here, " +
                                 ("ConditionUser = \"!@system\"" if has else "no ConditionUser = \"!@system\""))
        else:
            src = os.path.join(repo, "files", "system", "units", unit)
            pk = os.path.isfile(src) and (COND in unit_section(open(src).read())
                                          or all(c in unit_section(open(src).read()) for c in ROOT_CONDS))
            (ok if (has or pk) else bad)(f"nix {fn}: {unit}: adds to the packaged unit, which " +
                                         ("has the condition" if pk else "does not have the condition"))
if nix_seen >= 6:
    ok(f"{nix_seen} NixOS user-unit definitions read")
else:
    bad(f"only {nix_seen} NixOS user-unit definitions found: the parser is broken")

# ── 3. bluez's mpris-proxy gets a short stop timeout in both editions ─────────
# It once held a shutdown for 45 s on SIGTERM; a normal stop takes milliseconds.
dropin = os.path.join(repo, "files/system/units/10-rime-mpris-proxy-stop.conf")
lines = open(dropin).read().splitlines() if os.path.isfile(dropin) else []
(ok if "TimeoutStopSec=5s" in lines and "[Service]" in lines else bad)(
    "the bootc drop-in sets TimeoutStopSec=5s under [Service]")
(ok if re.search(r"COPY files/system/units/10-rime-mpris-proxy-stop\.conf\s+"
                 r"/usr/lib/systemd/user/mpris-proxy\.service\.d/[^\s/]+\.conf", joined) else bad)(
    "Containerfile.base installs it as a user drop-in for mpris-proxy.service")
fp = open(os.path.join(nixdir, "fedora-parity.nix")).read()
(ok if re.search(r'systemd\.user\.services\.mpris-proxy\.serviceConfig\.TimeoutStopSec\s*=\s*"5s"', fp) else bad)(
    "NixOS, which enables mpris-proxy itself, sets the same timeout")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
PY
