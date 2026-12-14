#!/usr/bin/env bash
# rime-user-sessions-unit: the login barrier (systemd-user-sessions.service) without network.target and
# remote-fs.target, on both editions (files/scripts/rime-user-sessions-unit says why). Runs the shipped script on
# systemd 262's unit as Fedora 45 and nixpkgs install it, on units it must refuse, and checks both editions use it.
# The NixOS boot with NetworkManager held is checks.fast-login.
set -u
cd "$(dirname "$0")/.." || exit 1
S=files/scripts/rime-user-sessions-unit
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "PASS  $1"; }
bad() { fail=$((fail + 1)); echo "FAIL  $1"; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT

# systemd 262's unit; $1 is where its helper lives (Fedora: /usr/lib/systemd, nixpkgs: the store).
upstream() {
    cat <<EOF
#  SPDX-License-Identifier: LGPL-2.1-or-later
#
#  This file is part of systemd.

[Unit]
Description=Permit User Sessions
Documentation=man:systemd-user-sessions.service(8)
After=remote-fs.target nss-user-lookup.target network.target home.mount

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$1/systemd-user-sessions start
ExecStop=$1/systemd-user-sessions stop
EOF
}

for ed in "fedora:/usr/lib/systemd" "nixos:/nix/store/avshcbcrykiffn4vlhmz848ab69wbp9n-systemd-262/lib/systemd"; do
    name=${ed%%:*}; dir=${ed#*:}
    upstream "$dir" > "$T/$name.in"
    out="$(bash "$S" "$T/$name.in" 2>"$T/$name.err")"; rc=$?
    printf '%s\n' "$out" > "$T/$name.out"
    [ "$rc" = 0 ] && ok "$name: rewritten" || bad "$name: rc=$rc $(cat "$T/$name.err")"
    after=$(grep '^After=' "$T/$name.out")
    [ "$after" = "After=nss-user-lookup.target home.mount" ] && ok "$name: After= keeps nss-user-lookup.target and home.mount only" \
        || bad "$name: After= is '$after'"
    case "$after" in *network*|*remote-fs*) bad "$name: still ordered after the network" ;; *) ok "$name: no network.target, no remote-fs.target" ;; esac
    [ "$(grep -c '^After=' "$T/$name.out")" = 1 ] && ok "$name: one After= line" || bad "$name: After= lines: $(grep -c '^After=' "$T/$name.out")"
    grep -qx 'WantsMountsFor=/home /var/home' "$T/$name.out" && ok "$name: a network-mounted /home or /var/home is still waited for" \
        || bad "$name: WantsMountsFor missing"
    # Every other line is systemd's own, in order: only the After= line is replaced (by comments, After=, WantsMountsFor=).
    if diff <(grep -v '^After=' "$T/$name.in") <(grep -vE '^(After=|WantsMountsFor=|# Rime OS|# remote-fs.target)' "$T/$name.out") >/dev/null; then
        ok "$name: every other line is systemd's"
    else
        bad "$name: other lines changed: $(diff <(grep -v '^After=' "$T/$name.in") <(grep -vE '^(After=|WantsMountsFor=|# Rime OS|# remote-fs.target)' "$T/$name.out") | head -3 | tr '\n' ' ')"
    fi
    [ "$(sed -n '/^\[Unit\]/,/^\[Service\]/p' "$T/$name.out" | grep -c '^WantsMountsFor=')" = 1 ] && ok "$name: WantsMountsFor= is in [Unit]" \
        || bad "$name: WantsMountsFor= is not in [Unit]"
    grep -qx "ExecStart=$dir/systemd-user-sessions start" "$T/$name.out" && ok "$name: ExecStart is systemd's" || bad "$name: ExecStart changed"
done

# Refusals: anything but the one ordering line it was written against fails the build, with nothing printed.
refuse() {
    local label="$1" file="$2" out rc
    out="$(bash "$S" "$file" 2>"$T/err")"; rc=$?
    if [ "$rc" != 0 ] && [ -z "$out" ] && grep -q 'rime-user-sessions-unit' "$T/err"; then
        ok "refuses $label (rc=$rc, nothing printed)"
    else
        bad "accepted $label: rc=$rc out='$out'"
    fi
}
upstream /usr/lib/systemd | sed 's/^After=.*/&  systemd-journald.service/' > "$T/r1"
refuse "a changed ordering line (one more dependency)" "$T/r1"
upstream /usr/lib/systemd | sed 's/^After=remote-fs.target /After=/' > "$T/r2"
refuse "a changed ordering line (one fewer dependency)" "$T/r2"
upstream /usr/lib/systemd | sed 's/^Documentation=.*/&\nAfter=network-online.target/' > "$T/r3"
refuse "a second After= line" "$T/r3"
upstream /usr/lib/systemd | grep -v '^After=' > "$T/r4"
refuse "no After= line" "$T/r4"
refuse "a missing file" "$T/does-not-exist"

# Both editions run it on their systemd's unit and ship the result.
CF=Containerfile.base
grep -qF 'COPY --chmod=0755 files/scripts/rime-user-sessions-unit /tmp/rime-user-sessions-unit' "$CF" \
    && grep -qF '/tmp/rime-user-sessions-unit "$u" > /tmp/systemd-user-sessions.service' "$CF" \
    && grep -qF 'u=/usr/lib/systemd/system/systemd-user-sessions.service' "$CF" \
    && grep -qF 'install -m 0644 /tmp/systemd-user-sessions.service "$u"' "$CF" \
    && ok "bootc: Containerfile.base rewrites Fedora's unit in place" || bad "bootc: Containerfile.base does not rewrite the unit"
NIX=nix/modules/desktop.nix
grep -qF 'files + "/scripts/rime-user-sessions-unit"' "$NIX" \
    && grep -qF '${config.systemd.package}/example/systemd/system/systemd-user-sessions.service' "$NIX" \
    && grep -qF 'systemd.suppressedSystemUnits = [ "systemd-user-sessions.service" ];' "$NIX" \
    && grep -qF 'systemd.packages = [ userSessionsUnit ];' "$NIX" \
    && grep -qF 'systemd.targets.multi-user.wants = [ "systemd-user-sessions.service" ];' "$NIX" \
    && ok "NixOS: desktop.nix replaces the upstream unit with the rewritten one" || bad "NixOS: desktop.nix does not replace the unit"
grep -qF "sed '/^\\[Service\\]\$/a X-RestartIfChanged=false' unit" "$NIX" \
    && ok "NixOS: the replacement keeps nixpkgs' X-RestartIfChanged=false" || bad "NixOS: X-RestartIfChanged=false not added"

# The shutdown half: rime-end-sessions ends the sessions before the network and remote mounts go, and only at
# shutdown. Run against a stub systemctl that logs what it is asked.
E=files/system/libexec/rime-end-sessions
mkdir -p "$T/bin"
cat > "$T/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "\$*" >> "$T/systemctl.log"
[ "\$1" = is-system-running ] && { cat "$T/state"; exit 1; }
exit 0
EOF
chmod +x "$T/bin/systemctl"
for state in stopping running degraded starting; do
    : > "$T/systemctl.log"; echo "$state" > "$T/state"
    PATH="$T/bin:$PATH" bash "$E"; rc=$?
    if [ "$state" = stopping ]; then
        grep -qx "stop session-\*.scope" "$T/systemctl.log" && [ "$rc" = 0 ] \
            && ok "at shutdown it stops every session scope (and waits: no --no-block)" || bad "stopping: rc=$rc $(tr '\n' ' ' < "$T/systemctl.log")"
    else
        ! grep -q '^stop' "$T/systemctl.log" && [ "$rc" = 0 ] \
            && ok "system $state (a stop by hand or a switch): no session is ended" || bad "$state: $(tr '\n' ' ' < "$T/systemctl.log")"
    fi
done
U=files/system/units/rime-end-sessions.service
grep -qx 'After=network.target remote-fs.target' "$U" && ok "bootc unit: ordered after the network and remote mounts, so it stops first" \
    || bad "bootc unit After="
! grep -qE '^(Before|RequiredBy)=' "$U" && grep -qx 'WantedBy=multi-user.target' "$U" \
    && ok "bootc unit: nothing waits for it at boot" || bad "bootc unit is waited for"
grep -qx 'ExecStop=/usr/libexec/rime-end-sessions' "$U" && grep -qx 'RemainAfterExit=yes' "$U" \
    && ok "bootc unit: stays active, so it has a stop to run" || bad "bootc unit ExecStop/RemainAfterExit"
grep -qF 'COPY files/system/units/rime-end-sessions.service' "$CF" && grep -qF 'systemctl enable rime-end-sessions.service' "$CF" \
    && ok "bootc: Containerfile.base installs and enables it" || bad "bootc: not installed"
grep -qF 'systemd.services.rime-end-sessions = {' "$NIX" && grep -qF 'after = [ "network.target" "remote-fs.target" ];' "$NIX" \
    && grep -qF 'libexec/rime-end-sessions";' "$NIX" && grep -qF 'restartIfChanged = false;' "$NIX" \
    && ok "NixOS: the same unit, and a live switch does not stop it" || bad "NixOS: rime-end-sessions missing"

if command -v shellcheck >/dev/null 2>&1; then
    shellcheck -S warning "$S" "$E" "$0" >/dev/null && ok "shellcheck clean" || bad "shellcheck"
fi

echo
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
