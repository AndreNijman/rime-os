# The session picked at the login screen survives a refused password (files/desktop/rime-greet/GreetContext.qml).
#
#   greet-retry  Rime's desktop, logged in through rime-greet with the keyboard, the way a person does it:
#                  1. the username; Alt+Right in the password field until the picker is on Rime Floating (labwc),
#                     which is not the default (Rime Tiling);
#                  2. a WRONG password: PAM refuses it (greetd's journal: pam_authenticate ... AUTH_ERR);
#                  3. the right password: Rime Floating starts (labwc runs as the user, Hyprland does not) and the
#                     greeter remembers rime-labwc;
#                  4. greetd's answer to the cancel of the refused attempt (Quickshell cancels after auth_error, and
#                     the PAM worker it is sent to has already ended: "unable to send message") is logged by the
#                     greeter as that, not shown in place of the refusal as "Auth unavailable".
#
# Mutants (passthru.mutants; each must FAIL):
#   picker-reset   a refused password puts the picker back on the remembered or default session
#   cancel-shown   the cancel's answer shown as an error again (the greeter before this check)
{ pkgs, self }:

let
  inherit (pkgs) lib;

  greetMutant = name: from: to: { lib, ... }: {
    nixpkgs.overlays = lib.mkAfter [
      (_: prev: {
        rime = prev.rime // {
          rime-ridge-files = prev.runCommand "rime-ridge-files-${name}" { } ''
            cp -r ${prev.rime.rime-ridge-files} $out; chmod -R u+w $out
            substituteInPlace $out/share/rime-greet/GreetContext.qml --replace-fail ${lib.escapeShellArg from} ${lib.escapeShellArg to}
          '';
        };
      })
    ];
  };

  mutantModules = {
    picker-reset = greetMutant "picker-reset"
      "        ctx.failed()\n"
      "        ctx.failed()\n        ctx._userPicked = false\n        ctx._selectWanted()\n";
    cancel-shown = greetMutant "cancel-shown"
      "if (!ctx.checking && Greetd.state === GreetdState.Inactive) {"
      "if (false) {";
  };

  test = mutant: pkgs.testers.runNixOSTest {
    name = "rime-greet-retry" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;

    nodes.machine = { lib, ... }: {
      imports = [ self.nixosModules.default ] ++ lib.optional (mutant != null) mutantModules.${mutant};
      rime.desktop.enable = true;
      users.users.rime = {
        isNormalUser = true;
        uid = 1000;
        initialPassword = "rime";
        extraGroups = [ "wheel" "video" "audio" "networkmanager" ];
      };
      virtualisation = {
        memorySize = 4096;
        cores = 4;
        qemu.options = [ "-vga none" "-device virtio-gpu-pci,xres=1280,yres=800" ];
      };
      # checks.desktop's VM graphics knobs (pixman for the greeter's sway and for labwc, Qt Quick in software).
      environment.sessionVariables = {
        WLR_RENDERER = "pixman";
        QT_QUICK_BACKEND = "software";
      };
      systemd.services.rime-flathub-setup.enable = lib.mkForce false;
    };

    testScript = ''
      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("greetd.service")
      machine.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'", timeout=120)
      machine.sleep(8)

      # The picker's order is the greeter's: a sorted glob over the session directory, entries with a TryExec that
      # is not installed left out. Nothing is remembered yet, so it starts on the named default, Rime Tiling.
      ids = machine.succeed(
          "for f in /etc/rime/wayland-sessions/*.desktop; do t=$(sed -n 's/^TryExec=//p' $f | head -n1);"
          " if [ -n \"$t\" ] && ! command -v \"$t\" >/dev/null; then continue; fi; basename $f .desktop; done"
      ).split()
      print("the picker:", ids)
      machine.fail("test -e /var/lib/rime-greet/last-session")
      steps = (ids.index("rime-labwc") - ids.index("hyprland")) % len(ids)
      assert steps > 0, ids

      with subtest("the username, then the picker moved to Rime Floating, then a wrong password: refused"):
          machine.send_chars("rime\n")   # no last-user yet: focus starts on the username field
          machine.sleep(2)
          for _ in range(steps):
              machine.send_key("alt-right")
              machine.sleep(1)
          machine.screenshot("picked-floating")
          machine.send_chars("not-the-password\n")
          machine.wait_until_succeeds("journalctl -b --no-pager -u greetd | grep -E 'pam_authenticate.*AUTH_ERR|authentication failure'", timeout=60)
          machine.sleep(5)
          machine.screenshot("refused")
          machine.fail("pgrep -u rime")

      with subtest("the right password starts the session that was picked, and the greeter remembers it"):
          machine.send_chars("rime\n")
          machine.wait_until_succeeds("pgrep -u rime -x labwc", timeout=180)
          machine.sleep(5)
          print(machine.succeed("ps -u rime -o pid=,comm=,args= | cut -c1-160"))
          machine.fail("pgrep -u rime -f '^([^ ]*/)?\\.?Hyprland( |$)'")
          machine.succeed("test \"$(cat /var/lib/rime-greet/last-session)\" = rime-labwc")
          machine.screenshot("floating")

      with subtest("greetd's answer to the refused attempt's cancel is logged as that, not shown as an error"):
          journal = machine.succeed("journalctl -b --no-pager -o cat | grep -E 'unable to send message|Auth unavailable|refused attempt' || true")
          print(journal)
          assert "greetd answered the cancel of a refused attempt" in journal, journal
    '';
  };
in
{
  greet-retry = test null // { mutants = lib.genAttrs (builtins.attrNames mutantModules) test; };
}
