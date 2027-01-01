{
  description = "Rime OS on NixOS: packages, NixOS modules, hosts and VM tests";

  inputs = {
    # Pinned nixos-unstable (decision A1). Moving the pin is a deliberate PR, never `nix flake update` by habit.
    nixpkgs.url = "github:NixOS/nixpkgs/c4761e97a7a1219b83355ea42658cecc5f6d9b40";

    # rime-shell is source only; its own flake is retired (PLAN.md D8). The release job bumps this input (A15).
    rime-shell = {
      url = "github:AndreNijman/rime-shell/main";
      flake = false;
    };
  };

  outputs = { self, nixpkgs, rime-shell }:
    let
      system = "x86_64-linux";
      lib = nixpkgs.lib;

      pkgs = import nixpkgs {
        inherit system;
        overlays = [ self.overlays.default ];
        # Same as nix/modules/base.nix: Rime ships NVIDIA, Steam and other unfree packages.
        config.allowUnfree = true;
      };

      # The phone kernel is cross-compiled here (nix/mobile/kernel); compiling it under emulation is not practical.
      mobilePkgs = pkgs.pkgsCross.aarch64-multiplatform;

      devVm = import ./nix/dev { inherit pkgs self; };
      devKernel = import ./nix/dev/dev-kernel.nix { inherit pkgs; };

      # The phone edition (nix/mobile, docs/nixos/mobile.md). Everything else in this flake is x86_64.
      mobileSystem = "aarch64-linux";
      armPkgs = import nixpkgs {
        system = mobileSystem;
        overlays = [ self.overlays.default ];
        config.allowUnfree = true;
      };
    in
    {
      # Every Rime package lives under pkgs.rime.* (nix/pkgs/default.nix). Modules use pkgs.rime.<name>, so
      # nothing but this file needs to know about flake inputs.
      overlays.default = final: _prev: {
        rime = final.callPackage ./nix/pkgs { rime-shell-src = rime-shell; };
      };

      packages.${system} = {
        inherit (pkgs.rime) rimed rime-shell rime-libexec rime-kernel rime-kernel-config rime-scx rime-branding rime-plymouth rime-greeting rime-terminal;
        rime-mobile-kernel = import ./nix/mobile/kernel { pkgs = mobilePkgs; };
        rime-mobile-kernel-config = mobilePkgs.callPackage ./nix/mobile/kernel/config.nix { };
        rime-anticheat-kernel = pkgs.rime.rime-anticheat.kernel;
        rime-anticheat-kernel-config = pkgs.rime.rime-anticheat.config;
        inherit (pkgs.rime) rime-hostlayer rime-bridge rime-bridge-payload rime-equibop rime-chatgpt rime-claude-desktop rime-helium;
        inherit (pkgs.rime) rime-mobile-provision;
        inherit (import ./nix/release { inherit pkgs self; }) rime-nix-release rime-release-plan rime-release-toplevels rime-release-catalogue rime-release-standin rime-bridge-payload-closure;
        # The Pixel 7a's boot and root image checker, and its early-boot ramdisk (nix/mobile/images, docs/mobile/images.md).
        inherit (import ./nix/mobile/images { inherit pkgs; hostPkgs = import nixpkgs { system = "aarch64-linux"; }; }) rime-mobile-image-check rime-mobile-stage1;
        # Drives and tests a phone from the computer it is plugged in to (nix/mobile/control, docs/mobile/control.md).
        rime-phone = import ./nix/mobile/control { inherit pkgs; };
      };

      packages.${mobileSystem} = {
        inherit (armPkgs.rime) rimed rime-libexec rime-hostlayer rime-branding;
      };

      nixosModules = {
        default = import ./nix/modules { overlay = self.overlays.default; };
        base = ./nix/modules/base.nix;
        desktop = ./nix/modules/desktop.nix;
        services = ./nix/modules/services.nix;
        kernel = ./nix/modules/kernel.nix;
        gaming = ./nix/modules/gaming.nix;
        security = ./nix/modules/security.nix;
        packages-catalogue = ./nix/modules/packages-catalogue.nix;
        hostlayer = ./nix/modules/hostlayer.nix;
        greeting = ./nix/modules/greeting.nix;
        terminal = ./nix/modules/terminal.nix;
      };

      # The generic system a fresh install gets (PLAN.md D9): installer/rime-install-nixos.sh copies this prebuilt
      # toplevel from a signed binary cache and runs nixos-install --system on it; nothing is evaluated on the
      # target. Every machine-specific value (LUKS UUID, keymap, hostname, timezone, locale) is in host.toml.
      nixosConfigurations.rime = lib.nixosSystem {
        modules = [
          self.nixosModules.default
          ./nix/hosts/profile.nix
          ./nix/installer/target.nix
          {
            nixpkgs.hostPlatform = system;
            rime.installTarget.enable = true;
            rime.kernel.enable = true;
            # This system is what a release ships (payload, installer, channel): under Secure Boot shim refuses an
            # unsigned kernel, so a kernel change without a committed MOK signature must fail evaluation here.
            rime.kernel.signing.require = true;
          }
        ];
      };

      nixosConfigurations.rime-vm = lib.nixosSystem {
        modules = [
          self.nixosModules.default
          ./nix/hosts/vm.nix
          # vm.nix sets no hostName (host.toml names the machine), which would name the toplevel "unnamed".
          { system.name = "rime-vm"; }
        ];
      };

      # The phone's system without a kernel or firmware choice: the boot image makes those (nix/mobile/default.nix).
      nixosConfigurations.rime-mobile = lib.nixosSystem {
        modules = [
          self.nixosModules.default
          ./nix/mobile
        ];
      };

      # Rime's kernel, built incrementally and booted in QEMU (nix/dev, docs/nixos/dev-kernel.md).
      apps.${system}.dev-kernel = {
        type = "app";
        program = "${devKernel.app}/bin/dev-kernel";
      };

      # The persistent development VM (nix/dev, docs/nixos/dev-vm.md): `nix run path:.#dev-vm -- start` in the rime-nix
      # container, or nix/dev/dev-vm on the host. The systems it boots are legacyPackages, so CI's per-output
      # evaluation (nix/ci/eval-each.sh: checks and packages) does not evaluate four more full systems.
      apps.${system}.dev-vm = {
        type = "app";
        program = "${devVm.app}/bin/dev-vm";
        meta.description = "A persistent Rime NixOS VM for development: start, rebuild, ssh, screenshot, stop";
      };
      legacyPackages.${system} = {
        dev-vm = devVm.vms;
        # nix-release.yml's matrix: the variant names and one toplevel per leg (nix/release/default.nix `matrix`).
        # Here, not in packages, so CI's per-output evaluation does not evaluate every variant once more.
        rime-release = (import ./nix/release { inherit pkgs self; }).matrix;
        # For nix/ci/eval-each.sh: checks and packages under one attribute, so one evaluator can take items of both.
        eval-items = { checks.${system} = self.checks.${system}; packages.${system} = self.packages.${system}; };
      };

      checks.${system} =
        import ./nix/tests { pkgs = import ./nix/tests/lib/test-pkgs.nix pkgs; inherit self; }
        // import ./nix/mobile/kernel/checks.nix { inherit pkgs mobilePkgs; }
        // {
          # No VM: the dev-vm app's shellcheck, its refusals (+ a mutant) and that the hyprland dev VM evaluates.
          dev-vm = devVm.check;
          # No VM and no kernel: shellcheck, and when dev-kernel must do a complete build (+ a mutant).
          dev-kernel = devKernel.check;
          # Cheap: proves the rime-vm system evaluates without building or downloading it.
          eval = pkgs.runCommand "rime-vm-eval" { } ''
            echo ${builtins.unsafeDiscardStringContext self.nixosConfigurations.rime-vm.config.system.build.toplevel.drvPath} > $out
          '';
        };

      # Built by .github/workflows/nix-mobile.yml on an ARM runner. nix.yml lists checks.x86_64-linux only.
      checks.${mobileSystem} = import ./nix/mobile/tests { pkgs = armPkgs; inherit self; } // {
        rimed-cargo-test = armPkgs.rime.rimed.cargoTest;
      };
    };
}
