# rimed and its helper daemons on a NixOS machine (PLAN.md 4.3): the services start under the hardening bootc ships,
# rimed answers on the system bus, and the CLI talks to it.
{ pkgs, self }:

let
  # services.thermald.enable = false leaves no thermald unit behind: a unit made of Rime's conditions alone has no
  # program to run, and rimed would find it.
  withoutThermald = (self.nixosConfigurations.rime-vm.extendModules {
    modules = [ ({ lib, ... }: { services.thermald.enable = lib.mkForce false; }) ];
  }).config.systemd.services;
in
assert self.nixosConfigurations.rime-vm.config.systemd.services ? thermald;
assert !(withoutThermald ? thermald);

pkgs.testers.runNixOSTest {
  name = "rime-rimed";

  # nixosModules.default sets nixpkgs.overlays (pkgs.rime.*), so nodes evaluate their own nixpkgs.
  node.pkgsReadOnly = false;

  nodes.machine = { ... }: {
    imports = [ self.nixosModules.default ];
    rime.services.enable = true;
    # An ordinary account whose user manager runs from boot, so the user units start without a login.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
    };
    # In thermald's place: the real one does not start in a VM (nix/modules/desktop.nix, whose condition this is).
    systemd.services.thermald = {
      wantedBy = [ "multi-user.target" ];
      unitConfig.ConditionPathExists = "!/run/rimed/cpu-limits-held";
      serviceConfig.ExecStart = "${pkgs.coreutils}/bin/sleep infinity";
    };
  };

  testScript = ''
    def user(cmd):
        return machine.succeed(f"su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 {cmd}'")

    machine.wait_for_unit("multi-user.target")

    with subtest("rimed is up and owns org.rimeos.Rimed1"):
        machine.wait_for_unit("rimed.service")
        # The unit is the shipped one, hardening included (a NixOS-generated unit would have none of it).
        assert machine.succeed("systemctl show -P MemoryDenyWriteExecute rimed.service").strip() == "yes"
        assert machine.succeed("systemctl show -P ProtectHome rimed.service").strip() == "yes"
        out = machine.succeed("busctl introspect org.rimeos.Rimed1 /org/rimeos/Rimed1")
        print(out)
        assert "org.rimeos.Rimed1" in out, "no org.rimeos.Rimed1 interface"
        # An unprivileged caller may talk to it (the bus policy's default context).
        user("busctl --system introspect org.rimeos.Rimed1 /org/rimeos/Rimed1 >/dev/null")

    with subtest("a call to org.rimeos.Rimed1 starts rimed through the activation file"):
        machine.succeed("systemctl stop rimed.service")
        machine.fail("systemctl is-active rimed.service")
        user("busctl --system introspect org.rimeos.Rimed1 /org/rimeos/Rimed1 >/dev/null")
        assert machine.succeed("systemctl is-active rimed.service").strip() == "active"

    # What a killed rimed held, given back by systemd (ExecStopPost=rimed --release). The unit tests show what the
    # release does; only a running systemd shows that it runs after a SIGKILL, that /run/rimed outlives the service,
    # and that thermald's condition and start work on units in /etc.
    with subtest("a killed rimed gives thermald and the game settings back"):
        machine.wait_for_unit("rimed.service")
        machine.succeed("echo 1 > /tmp/knob")
        machine.succeed("""echo '{"thermald_paused":true,"thermald_enabled":true,"before":[]}' > /run/rimed/cpu-limits.json""")
        machine.succeed("""echo '[{"IrqAffinity":{"path":"/tmp/knob","cpus":"0-3"}}]' > /run/rimed/game.json""")
        machine.succeed("touch /run/rimed/cpu-limits-held")
        machine.succeed("systemctl stop thermald.service")
        machine.succeed("systemctl start thermald.service")
        machine.fail("systemctl is-active thermald.service")
        # Not started again by systemd, so what follows is the stop's doing and not the next start's.
        machine.succeed("mkdir -p /run/systemd/system/rimed.service.d")
        machine.succeed("printf '[Service]\nRestart=no\n' > /run/systemd/system/rimed.service.d/test.conf")
        machine.succeed("systemctl daemon-reload")
        machine.succeed("systemctl kill -s KILL rimed.service")
        machine.wait_until_succeeds("systemctl is-active thermald.service", timeout=30)
        machine.wait_until_fails("systemctl is-active rimed.service", timeout=30)
        assert machine.succeed("cat /tmp/knob").strip() == "0-3"
        assert machine.succeed("ls -A /run/rimed").strip() == "", machine.succeed("ls -A /run/rimed")
        machine.succeed("rm -r /run/systemd/system/rimed.service.d && systemctl daemon-reload")
        machine.succeed("systemctl reset-failed rimed.service && systemctl start rimed.service")

    with subtest("the rime CLI"):
        print(machine.succeed("rime --version"))
        print(machine.succeed("rime status"))
        print(user("rime status"))

    with subtest("rime-secretd: running, state 0700 under its old name"):
        machine.wait_for_unit("rime-secretd.service")
        assert machine.succeed("systemctl show -P ProtectSystem rime-secretd.service").strip() == "full"
        caps = machine.succeed("systemctl show -P CapabilityBoundingSet rime-secretd.service").split()
        assert sorted(caps) == ["cap_setgid", "cap_setuid", "cap_sys_ptrace"], caps
        machine.succeed("test -L /var/lib/rime-secretd")
        assert machine.succeed("stat -c %a /var/lib/apex-secretd").strip() == "700"

    with subtest("rime-lid: enabled, and on a machine without a lid it ends cleanly"):
        machine.succeed("systemctl is-enabled rime-lid.service")
        machine.wait_until_succeeds("test \"$(systemctl show -P SubState rime-lid.service)\" != start", timeout=60)
        machine.sleep(2)
        # Exactly one clean run. A driver that crashes sits in activating/auto-restart (Restart=on-failure) for most
        # of a minute before it reads "failed", so "not failed" alone would pass a crash loop.
        state = machine.succeed("systemctl show -p ActiveState -p Result -p NRestarts rime-lid.service").split()
        print(state)
        assert sorted(state) == ["ActiveState=inactive", "NRestarts=0", "Result=success"], state

    with subtest("polkit actions are installed"):
        # The four ids the daemon and the agent runtime name (Containerfile.base asserts the same four).
        for action in ("org.rimeos.rimed.manage-power", "org.rimeos.rimed.manage-battery",
                       "org.rimeos.agent.system-access", "org.rimeos.agent.break-glass"):
            machine.succeed(f"pkaction --action-id {action}")

    with subtest("the rescue target rime recover looks for is where the NixOS build looks"):
        machine.succeed("test -e /etc/systemd/system/rescue.target")

    with subtest("the AI model store (tmpfiles)"):
        assert machine.succeed("stat -c %a /var/lib/rime/ai/staging").strip() == "700"
        assert machine.succeed("stat -c %a /var/lib/rime/ai/models/blobs").strip() == "755"

    with subtest("user units: rime-remoted enabled for every account, the opt-in ones are not"):
        machine.wait_for_unit("user@1000.service")
        assert user("systemctl --user is-enabled rime-remoted.service").strip() == "enabled"
        # Not enabled: NixOS links the shipped units in ("linked-runtime"), nothing pulls them in by itself.
        for unit in ("rime-agentd", "rime-aid"):
            state = user(f"systemctl --user is-enabled {unit}.service || true").strip()
            print(unit, state)
            assert state not in ("enabled", "enabled-runtime"), f"{unit}: {state}"
        # remoted's Wants= starts the agent runtime.
        machine.wait_until_succeeds("su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 systemctl --user is-active rime-agentd.service'", timeout=60)
        # rime-agentd keeps the PATH the package wrote for NixOS (no NixOS drop-in replaced it).
        env = user("systemctl --user show -P Environment rime-agentd.service")
        assert "/run/current-system/sw/bin" in env and "/usr/bin" not in env, env
        assert user("systemctl --user show -P ReadOnlyPaths rime-aid.service").strip() == "/var/lib/rime/ai"
        # The shipped [Install] lets an account opt in (what `rime agent enable` runs), and back out.
        user("systemctl --user enable rime-agentd.service")
        assert user("systemctl --user is-enabled rime-agentd.service").strip() == "enabled"
        user("systemctl --user disable rime-agentd.service")
  '';
}
