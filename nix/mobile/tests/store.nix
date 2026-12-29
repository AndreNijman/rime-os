# mobile-store: on the rime-mobile system `rime install` installs, and Rime Apps finds, gets, updates and removes an app
# as the phone's user, from a repository signed the way Flathub's is.
#
# No KVM, as in boot.nix. The app's life itself is store.py.
{ pkgs, self }:

let
  repo = import ./store-repo.nix { inherit pkgs; arch = "aarch64"; };
  # An Android app in two parts, made from nothing and signed by nobody in particular.
  file = pkgs.runCommand "test-app-file" { nativeBuildInputs = [ pkgs.python3 pkgs.openssl ]; } ''
    mkdir $out keys
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=${../store} python3 -c '
    import os, test_apk as t
    t.keys("keys", "someone")
    app = lambda **how: t.sign(t.make("org.rime.notes", 2, "Test Notes", **how), "keys/someone")
    t.bundle(os.environ["out"] + "/Notes.apks", base=app(may=["CAMERA"]), arm=app(split="config.arm64_v8a", abis=["arm64-v8a"]))
    '
  '';
in
pkgs.testers.runNixOSTest {
  name = "rime-mobile-store";

  # nixosModules.default sets nixpkgs.overlays (pkgs.rime.*), so nodes evaluate their own nixpkgs.
  node.pkgsReadOnly = false;
  requiredFeatures.kvm = false;
  qemu.package = pkgs.callPackage ../../tests/lib/rime-qemu.nix {
    qemu = pkgs.qemu_test;
    guest = "aarch64";
  };

  nodes.machine = { lib, ... }: {
    imports = [
      self.nixosModules.default
      ../default.nix
    ];
    boot.initrd.enable = lib.mkForce true;
    virtualisation = {
      cores = 4;
      memorySize = 3072;
      additionalPaths = [ repo file ];
      qemu.options = [
        "-machine accel=tcg"
        "-cpu cortex-a76"
        "-device virtio-gpu-pci,xres=1080,yres=2400"
      ];
    };
    # The phone's user, as the installer makes one.
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      extraGroups = [ "wheel" ];
      password = "2580";
    };
    environment.systemPackages = [ pkgs.python3 pkgs.glib.bin ];
  };

  testScript = ''
    import json
    from datetime import timedelta

    slow = timedelta(minutes=15)

    machine.start()
    machine.wait_for_console_text("Reached target Multi-User System", timeout=timedelta(minutes=30))
    machine.wait_for_unit("multi-user.target", timeout=slow)

    # In alice's own session, which is what polkit asks about. By its full path: her systemd looks for a bare name
    # elsewhere, whatever PATH the program itself is given.
    def as_alice(command):
        return f"systemd-run --user --machine=alice@ --wait --pipe --collect --setenv=PATH=/run/current-system/sw/bin /run/current-system/sw/bin/{command} 2>&1"

    def in_session(command):
        return (
            "runuser -u alice -- env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 "
            f"XDG_DATA_DIRS=/run/current-system/sw/share {command}"
        )

    with subtest("Flathub is set up, and stands for the test's repository from here on"):
        machine.wait_for_unit("rime-flathub-setup.service", timeout=slow)
        assert "https://dl.flathub.org/repo/" in machine.succeed("flatpak remotes --system --columns=url")
        machine.succeed("flatpak remote-modify --system flathub --url=file://${repo}/1 --gpg-import=${repo}/key")

    with subtest("rime install works on the phone, and says why where it cannot"):
        out = machine.succeed("rime install org.rime.TestHello 2>&1")
        assert "installed from flathub: org.rime.TestHello" in out, out
        assert "hello from build 1" in machine.succeed(as_alice("flatpak run org.rime.TestHello"))
        assert "org.rime.TestHello" in machine.succeed("rime pkg list 2>&1")
        machine.succeed("rime remove org.rime.TestHello 2>&1")
        for name, why in {"steam": "part of a system for PCs", "spotify": "no ARM build", "htop": "for PCs only"}.items():
            out = machine.fail(f"rime install {name} 2>&1")
            assert why in out and "nothing was installed" in out, out

    with subtest("the phone's user gets, updates and removes an app"):
        # Flatpak lets whoever is at the screen do this, so the phone's own session has to be up. A session is there
        # sooner, but the first few end again while the test's screen is still being found.
        machine.wait_until_succeeds(in_session("rime-shell-mobile ipc call mobile status") + " | jq -e .ready", timeout=slow)
        print(machine.succeed(as_alice("python3 ${./store.py} first")))
        machine.succeed("test -e /var/lib/flatpak/exports/share/applications/org.rime.TestHello.desktop")
        machine.succeed("flatpak remote-modify --system flathub --url=file://${repo}/2")
        print(machine.succeed(as_alice("python3 ${./store.py} second")))
        machine.fail("test -e /var/lib/flatpak/exports/share/applications/org.rime.TestHello.desktop")

    with subtest("Rime Apps opens, with the list in it"):
        machine.succeed(in_session("sh -c 'rime-apps > /tmp/apps.log 2>&1 &'"))
        try:
            machine.wait_until_succeeds(in_session("rime-apps ipc call store status") + " | jq -e '.state.catalog == \"ready\"'", timeout=slow)
        finally:
            print(machine.succeed("cat /tmp/apps.log"))
        status = json.loads(machine.succeed(in_session("rime-apps ipc call store status")))
        assert status["pages"] == ["HomePage"] and status["state"]["count"] == 1, status

    with subtest("an Android app's file opens there, from a terminal and by its type"):
        assert "without sudo" in machine.fail("rime install ${file}/Notes.apks 2>&1")
        out = machine.succeed(in_session("rime install ${file}/Notes.apks 2>&1"))
        assert "Notes.apks is open in Apps" in out, out
        # The page is all there is to see here: this phone has no Android on it to say what fits.
        machine.wait_until_succeeds(in_session("rime-apps ipc call store status") + " | jq -e '.pages[-1] == \"FilePage\"'", timeout=slow)
        kind = machine.succeed(in_session("gio info -a standard::content-type ${file}/Notes.apks"))
        assert "application/x-rime-android-bundle" in kind, kind
        for kind in ("application/x-rime-android-bundle", "application/vnd.android.package-archive"):
            assert "org.rimeos.Apps.desktop" in machine.succeed(in_session(f"gio mime {kind}")).splitlines()[0], kind
  '';
}
