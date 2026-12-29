#!/usr/bin/env bash
# rimed is the only writer of the CPU governor: gamemoded's helper for it is refused, in both editions, and nothing
# else gamemoded does is.
#
# The rules are run, not grepped: node plays polkitd, which loads the .rules files of every directory in the order of
# their names and takes the first answer. gamemode's own rule is the one that has to lose.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/rime-gamemode-governor.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

fail=0
check() { # check <what> <expected> <actual>
    if [[ "$2" == "$3" ]]; then printf 'PASS  %s\n' "$1"; else
        printf 'FAIL  %s: expected "%s", got "%s"\n' "$1" "$2" "$3"
        fail=1
    fi
}

RULE=files/system/polkit-1/rules.d/10-rime-gamemode-governor.rules

# What gamemode 1.8 ships as gamemode.rules.
cat > "$WORK/gamemode.rules" <<'EOF'
polkit.addRule(function (action, subject) {
    if ((action.id == "com.feralinteractive.GameMode.governor-helper" ||
         action.id == "com.feralinteractive.GameMode.gpu-helper" ||
         action.id == "com.feralinteractive.GameMode.cpu-helper" ||
         action.id == "com.feralinteractive.GameMode.procsys-helper") &&
        subject.isInGroup("gamemode"))
    {
        return polkit.Result.YES;
    }
});
EOF

cat > "$WORK/polkitd.js" <<'EOF'
// polkitd.js <directory> <action>: the answer for a member of the gamemode group.
const fs = require("fs"), path = require("path"), vm = require("vm");
const [dir, id] = process.argv.slice(2);
const rules = [];
const polkit = { Result: { YES: "yes", NO: "no", NOT_HANDLED: null }, addRule: (f) => rules.push(f) };
for (const f of fs.readdirSync(dir).filter((f) => f.endsWith(".rules")).sort())
    vm.runInNewContext(fs.readFileSync(path.join(dir, f), "utf8"), { polkit });
const subject = { user: "alice", local: true, active: true, isInGroup: (g) => g === "gamemode" };
let answer = "default";
for (const f of rules) {
    const r = f({ id, lookup: () => undefined }, subject);
    if (r) { answer = r; break; }
}
console.log(answer);
EOF

ask() { node "$WORK/polkitd.js" "$1" "com.feralinteractive.GameMode.$2"; }

# bootc: under the name Containerfile.base installs it by.
bootc="$(grep -oE '/usr/share/polkit-1/rules\.d/[^ ]*gamemode-governor\.rules' "$ROOT/Containerfile.base" | head -n1 || true)"
check "bootc installs the rule" /usr/share/polkit-1/rules.d/10-rime-gamemode-governor.rules "$bootc"
mkdir "$WORK/bootc" "$WORK/nixos"
cp "$WORK/gamemode.rules" "$WORK/bootc/"
if [[ -n "$bootc" ]]; then cp "$ROOT/$RULE" "$WORK/bootc/${bootc##*/}"; fi
check "bootc: gamemoded may not write the governor" no "$(ask "$WORK/bootc" governor-helper)"

# NixOS: security.polkit.extraConfig is /etc/polkit-1/rules.d/10-nixos.rules.
cp "$WORK/gamemode.rules" "$WORK/nixos/"
if grep -qF "security.polkit.extraConfig = builtins.readFile ../../$RULE;" "$ROOT/nix/modules/gaming.nix"; then
    cp "$ROOT/$RULE" "$WORK/nixos/10-nixos.rules"
fi
check "NixOS: gamemoded may not write the governor" no "$(ask "$WORK/nixos" governor-helper)"

for helper in gpu-helper cpu-helper procsys-helper; do
    check "$helper is left to gamemode's own rule" yes "$(ask "$WORK/bootc" "$helper")"
done

exit "$fail"
