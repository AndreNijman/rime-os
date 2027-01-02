# Fedora defaults Rime relied on without saying so (PLAN.md 4.12, last row; docs/nixos/fedora-defaults.md).
#
# Fedora 45 bootc gave every Rime machine these through packages, presets and the image's own files. NixOS
# does not, and nothing else on feat/nixos set them. Each one was measured on katana (Rime 2026.11.01,
# read-only) and against the evaluated rime-vm toplevel before it was added here; the doc names the evidence.
# Everything is mkDefault, so a host or another area can still choose differently.
#
# nix/tests/fedora-parity.nix checks every line in a VM, and fails against a machine with
# rime.fedoraParity.enable = false.
{ config, lib, pkgs, ... }:

let
  cfg = config.rime.fedoraParity;
  files = ../../files;
  nm = config.networking.networkmanager.enable;
  desktop = config.rime.desktop.enable;
  gpgAgent = config.programs.gnupg.agent;
  # setuid/setcap programs (security.wrappers): /usr/bin/<name> must reach the wrapper, not sw/bin's plain copy.
  wrappers = builtins.attrNames config.security.wrappers;
  wrapperNames = lib.concatMapStringsSep " " lib.escapeShellArg wrappers;
  wrapperCase = lib.concatMapStringsSep "|" lib.escapeShellArg ([ "rime-fhs-no-wrapper" ] ++ wrappers);
in
{
  options.rime.fedoraParity.enable = lib.mkOption {
    type = lib.types.bool;
    default = true;
    description = ''
      Keep the Fedora defaults Rime relied on implicitly: firmware, zram swap, /tmp on tmpfs, zsh as the
      default shell for new accounts, NetworkManager's Wi-Fi and connectivity settings, fontconfig's Noto
      defaults and the udev rules and user units Fedora's packages enabled. See docs/nixos/fedora-defaults.md.
    '';
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
      # Fedora installs linux-firmware (+ amd-ucode-firmware, wireless-regdb) on every machine. NixOS ships no
      # firmware unless asked; nixos-generate-config asks through not-detected.nix, which Rime cannot count on.
      # Without it: no Intel/MediaTek/Realtek Wi-Fi, no Bluetooth, no AMD/Intel GPU firmware.
      # CPU microcode is NOT set here: it is per CPU vendor, and the host layer (D2) owns hardware facts.
      hardware.enableRedistributableFirmware = lib.mkDefault true;
      # The first package with a file wins (checks.wifi-firmware).
      hardware.firmware = lib.mkIf config.hardware.enableRedistributableFirmware (
        lib.mkBefore [ (pkgs.callPackage ../pkgs/mt7925-firmware.nix { }) ]
      );

      # zram-generator-defaults (Containerfile.core:1296-1310): katana's /usr/lib/systemd/zram-generator.conf
      # is `zram-size = min(ram, 8192)`, zstd. Without swap systemd-oomd degrades and OOM is abrupt.
      zramSwap = {
        enable = lib.mkDefault true;
        algorithm = lib.mkDefault "zstd";
        memoryPercent = lib.mkDefault 100;
        memoryMax = lib.mkDefault (8 * 1024 * 1024 * 1024);
      };
      # zram already compresses; the kernel's zswap in front of it does so a second time (docs/swap.md).
      systemd.tmpfiles.rules = lib.mkIf config.zramSwap.enable (
        lib.filter (line: line != "" && !lib.hasPrefix "#" line)
          (lib.splitString "\n" (builtins.readFile ../../files/system/tmpfiles.d/rime-zswap.conf))
      );

      # Fedora mounts /tmp as tmpfs (systemd's tmp.mount; katana: `tmpfs /tmp`), so it is empty after every
      # boot. NixOS keeps /tmp on the root filesystem and never clears it. Nix builds go to /var/tmp instead of
      # the RAM-backed /tmp (the NixOS manual's advice when /tmp is a tmpfs).
      boot.tmp.useTmpfs = lib.mkDefault true;
      systemd.services.nix-daemon.environment.TMPDIR = lib.mkIf config.nix.enable (lib.mkDefault "/var/tmp");

      # glibc-langpack-en (Containerfile.core:1450): every English locale. NixOS builds only C.UTF-8 and
      # defaultLocale, so a machine moved with LANG=en_AU.UTF-8 (or a `localectl set-locale` to en_GB) got the C
      # locale: no UTF-8, wrong dates and units. The UTF-8 English locales glibc knows (localedata/SUPPORTED).
      i18n.supportedLocales = lib.mkDefault (lib.unique (
        [ "C.UTF-8/UTF-8" "${config.i18n.defaultLocale}/UTF-8" ]
        ++ map (l: "en_${l}.UTF-8/UTF-8") [ "AU" "BW" "CA" "DK" "GB" "HK" "IE" "NZ" "PH" "SC" "SG" "US" "ZA" "ZW" ]
        # UTF-8 only in glibc, so named without the codeset (LANG=en_IN.UTF-8 still finds them)
        ++ map (l: "en_${l}/UTF-8") [ "AG" "IL" "IN" "NG" "ZM" ]
      ));

      # zsh is the default login shell for accounts created from here on (Containerfile.core:2569-2591): the
      # useradd DEFAULT, not existing or declared accounts. The installer and `useradd` read /etc/default/useradd;
      # `rime user` names its shell itself. programs.zsh puts zsh in /etc/shells and writes /etc/zshrc, which
      # base.nix's profile snippets (programs.zsh.*ShellInit) need to run at all.
      programs.zsh.enable = lib.mkDefault true;
      environment.etc."default/useradd".text = lib.mkIf config.programs.zsh.enable (lib.mkForce ''
        GROUP=100
        HOME=/home
        SHELL=/run/current-system/sw/bin/zsh
      '');
      # Fedora's zsh ships /etc/skel/.zshrc, so a new account's first zsh finds one; NixOS ships none, and the
      # first console login stopped in zsh-newuser-install's menu (installer2 OVMF firstboot). The same stock
      # skeleton, a real file (useradd -m copies a symlink as a symlink into the read-only store):
      # rime-shell-firstrun recognises it (is_stock_zshrc: its first line, compinit + COMPLETE_IN_WORD only) and
      # replaces it with Rime's zsh configuration at the first desktop login, exactly as on Fedora.
      environment.etc."skel/.zshrc" = lib.mkIf config.programs.zsh.enable {
        mode = "0644";
        text = ''
          # .zshrc is sourced in interactive shells.
          # It should contain commands to set up aliases,
          # functions, options, key bindings, etc.
          #

          autoload -U compinit
          compinit

          #allow tab completion in the middle of a word
          setopt COMPLETE_IN_WORD
        '';
      };
    }

    {
      # The shell and developer tools bootc Rime ships on every machine (Containerfile.core stage 5b, "node/gcc for
      # Rime's own tools", gh by Andre's 2026-10-14 call, sing-box; stage 5b2, the zsh stack, starship and zellij;
      # stage 1746, the editors). The NixOS port carried the desktop's packages but none of these, so a moved home's
      # zshrc lost its prompt, its ls/cat/grep/cd aliases and its plugins without a word, and anything a user had
      # built on them (an ssh route through sing-box, a status line) stopped. socat, lsof, file, pciutils, usbutils
      # and xxd are the small tools a Fedora machine always had on its PATH.
      environment.systemPackages = with pkgs; [
        # stage 5b2: zsh + the interactive stack (zsh itself is programs.zsh above)
        zsh-autosuggestions
        zsh-syntax-highlighting
        fish
        nushell
        tmux
        eza
        bat
        zoxide
        fzf
        ripgrep
        fd
        starship
        zellij
        # stage 5b: the developer floor
        nodejs
        gcc
        binutils
        gnumake
        gh
        sing-box
        # stage 1746: the editors
        neovim
        nano
        # what every Fedora machine had on its PATH
        socat
        lsof
        file
        pciutils
        usbutils
        smartmontools
        unixtools.xxd
        psmisc # killall, fuser, pstree
        zip
      ] ++ lib.optional (gpgAgent.enable && gpgAgent.pinentryPackage != null) gpgAgent.pinentryPackage;

      # GnuPG, in every Fedora image. Without it a moved home whose gitconfig has commit.gpgsign=true cannot commit.
      # The module puts gpg on the PATH, starts gpg-agent from its user socket, and names the pinentry in
      # /etc/gnupg/gpg-agent.conf. The pinentry is on the PATH too (above), so /usr/bin/pinentry and
      # /usr/bin/pinentry-curses, which a moved ~/.gnupg/gpg-agent.conf may name, exist.
      # enableSSHSupport stays off: the session's ssh agent is not gpg-agent's to replace.
      programs.gnupg.agent.enable = lib.mkDefault true;
      # Qt on every desktop: the GNOME one needs gcr's prompter on the session bus. It asks in the terminal when
      # there is no display. Stronger than nixpkgs' graphical default (1100), weaker than Plasma's mkDefault, which
      # names the same package (two mkDefaults would conflict).
      programs.gnupg.agent.pinentryPackage = lib.mkIf desktop (lib.mkOverride 1050 pkgs.pinentry-qt);
      # The seeded zshrc sources the plugins from ${sw}/share/zsh-{autosuggestions,syntax-highlighting}; NixOS links
      # no share/ subtree it is not told about.
      environment.pathsToLink = [ "/share/zsh-autosuggestions" "/share/zsh-syntax-highlighting" ];

      # A terminal's own terminfo entry wherever it is used from: ssh into a Rime machine from Ghostty (TERM
      # xterm-ghostty), kitty or WezTerm otherwise leaves tmux, zsh's line editor and every TUI guessing.
      environment.enableAllTerminfo = lib.mkDefault true;

      # Paths a home written on bootc Rime names literally. A moved ~/.zshrc sources the plugins from /usr/share;
      # user units, scripts and #! lines name /usr/bin/<program> and /bin/bash (Fedora: /bin -> usr/bin), and
      # NixOS has only /usr/bin/env and /bin/sh. Without these a moved machine's user units failed with 203/EXEC
      # and #!/bin/bash scripts (a Claude Code status line, ~/.local/bin helpers) did not start.
      systemd.tmpfiles.rules = [
        "L+ /usr/share/zsh-autosuggestions - - - - /run/current-system/sw/share/zsh-autosuggestions"
        "L+ /usr/share/zsh-syntax-highlighting - - - - /run/current-system/sw/share/zsh-syntax-highlighting"
      ];
      # Every program of the system profile under /usr/bin, /usr/sbin and /bin, as a link to its
      # /run/current-system/sw/bin name (so it follows every generation). A setuid/setcap program (sudo, su, ping,
      # mount, passwd ...) links to its /run/wrappers/bin wrapper instead: sw/bin's copy has no setuid bit, so
      # /usr/bin/sudo would otherwise refuse to run. Runs at boot and at every switch. Never replaces an entry it
      # did not make (/usr/bin/env, /bin/sh, anything an admin put there); its own links are removed or repointed
      # when the new system no longer has that program or now wraps it.
      #
      # It runs in the initrd on every boot, over ~1,350 links per directory: no process per link. A version that
      # ran readlink and a $(...) per link started ~8,000 processes and added 9 s to every boot of a ThinkPad L16.
      # Now: one find per directory, everything else bash builtins; ln only for a link that is missing.
      system.activationScripts.rimeFhsPrograms = lib.stringAfter [ "binsh" "usrbinenv" ] ''
        rime_fhs_bin="$systemConfig/sw/bin"
        # sets rime_fhs_t to where NAME's link should point ("" = nowhere); a function, not $(...): no fork
        rime_fhs_target() {
          case "$1" in
            ${wrapperCase}) rime_fhs_t="/run/wrappers/bin/$1" ;;
            *) if [ -e "$rime_fhs_bin/$1" ]; then rime_fhs_t="/run/current-system/sw/bin/$1"; else rime_fhs_t=""; fi ;;
          esac
        }
        for rime_fhs_dir in /usr/bin /usr/sbin /bin; do
          mkdir -p "$rime_fhs_dir"
          # name and target of every link, NUL-separated (one process for the whole directory)
          find "$rime_fhs_dir" -mindepth 1 -maxdepth 1 -type l -printf '%f\0%l\0' |
            while IFS= read -r -d "" rime_fhs_name && IFS= read -r -d "" rime_fhs_to; do
              case "$rime_fhs_to" in
                /run/current-system/sw/bin/*|/run/wrappers/bin/*)
                  rime_fhs_target "$rime_fhs_name"
                  [ "$rime_fhs_t" = "$rime_fhs_to" ] || rm -f "$rime_fhs_dir/$rime_fhs_name"
                  ;;
              esac
            done
          for rime_fhs_name in ${wrapperNames} "$rime_fhs_bin"/*; do
            rime_fhs_name="''${rime_fhs_name##*/}"
            [ -e "$rime_fhs_dir/$rime_fhs_name" ] || [ -L "$rime_fhs_dir/$rime_fhs_name" ] && continue
            rime_fhs_target "$rime_fhs_name"
            [ -n "$rime_fhs_t" ] && ln -s "$rime_fhs_t" "$rime_fhs_dir/$rime_fhs_name"
          done
        done
      '';
    }

    (lib.mkIf nm {
      # Rime's own two NetworkManager drop-ins (Containerfile.base:303-356), the same files: Wi-Fi power saving
      # off (the MT7925 resume fix and the lid-closed VPN) and connectivity checking (captive portals).
      # TODO(handover): the check URI is Fedora's; after the pivot that is a party a NixOS machine did not talk
      # to before. Andre picks the endpoint (rimeos.com would need a Cloudflare route).
      environment.etc."NetworkManager/conf.d/20-rime-wifi-powersave.conf".source =
        files + "/system/NetworkManager/20-rime-wifi-powersave.conf";
      environment.etc."NetworkManager/conf.d/21-rime-connectivity.conf".source =
        files + "/system/NetworkManager/21-rime-connectivity.conf";

      # Fedora's NetworkManager package defaults (/usr/lib/NetworkManager/conf.d on katana):
      # 22-wifi-mac-addr.conf, a stable random MAC per Wi-Fi network instead of the hardware one;
      # 24-clat-auto.conf, IPv4 over IPv6-only networks with NAT64 (nixpkgs builds NetworkManager with clat).
      networking.networkmanager.wifi.macAddress = lib.mkDefault "stable-ssid";
      networking.networkmanager.settings."connection-24-clat-auto"."ipv4.clat" = lib.mkDefault 1;

      # Fedora's NetworkManager package also ships /usr/share/polkit-1/rules.d/org.freedesktop.NetworkManager.rules:
      # an administrator (wheel) at the machine adds or changes a system-wide connection (joining a new Wi-Fi network
      # from the Shell) without a password. NixOS ships no such rule, so a moved Fedora admin was asked for a password
      # Fedora never asked for, and joining a network failed when the prompt was dismissed. One step narrower than
      # Fedora's rule: the session must also be the ACTIVE one (the seat's foreground), so a background session of the
      # same admin (another VT, a lingering login) is still asked.
      security.polkit.extraConfig = ''
        polkit.addRule(function(action, subject) {
            if (action.id == "org.freedesktop.NetworkManager.settings.modify.system" &&
                subject.isInGroup("wheel") && subject.local && subject.active) {
                return polkit.Result.YES;
            }
        });
      '';
    })

    (lib.mkIf desktop {
      # Fedora's fontconfig resolves the generic families to Noto (katana: fc-match sans-serif = Noto Sans,
      # serif = Noto Serif, monospace = Noto Sans Mono, emoji = Noto Color Emoji). NixOS defaults to DejaVu.
      fonts.fontconfig.defaultFonts = {
        sansSerif = lib.mkDefault [ "Noto Sans" ];
        serif = lib.mkDefault [ "Noto Serif" ];
        monospace = lib.mkDefault [ "Noto Sans Mono" ];
        emoji = lib.mkDefault [ "Noto Color Emoji" ];
      };

      # The nixpkgs switcheroo-control module installs the daemon but not its udev rule
      # (30-discrete-gpu.rules), so no GPU is ever tagged discrete and "launch on the dGPU" offers nothing.
      services.udev.packages = lib.mkIf config.services.switcherooControl.enable [
        config.services.switcherooControl.package
      ];

      # libinput's udev rules (80-libinput-device-groups, 90-libinput-fuzz-override): tablet/pad pairing and
      # touchpad fuzz reset. NixOS installs them only with X11 (services.libinput defaults to xserver.enable).
      services.libinput.enable = lib.mkDefault true;

      # Fedora's hyprlock package ships /etc/pam.d/hyprlock. hyprlock is on the system profile (desktop.nix);
      # run without a PAM service it falls through to "other", which denies: a lock nobody can open.
      security.pam.services.hyprlock = { };

      # Packages Fedora installed on Rime: ipp-usb (driverless USB printers and scanners, 71-ipp-usb.rules)
      # and usbmuxd (iPhone USB: tethering, files; 39-usbmuxd.rules).
      services.ipp-usb.enable = lib.mkDefault true;
      services.usbmuxd.enable = lib.mkDefault true;
    })

    (lib.mkIf config.services.fwupd.enable {
      # Fedora's fwupd names no ESP: it finds the EFI System Partition itself through UDisks2 (mounted or not; katana
      # with nothing mounted: uefi_capsule "ready"). The nixpkgs module pins EspLocation to efiSysMountPoint (/boot).
      # Where the ESP is, is a fact about the MACHINE (rootfs.nix): /boot is the ESP on a fresh install, but bootc's
      # own /boot (ext4, or a directory of the top level) on a machine moved from bootc, where the pin made fwupd
      # report "UEFI ESP partition not detected or configured" and never offer a UEFI capsule update (the L16,
      # 2026-11-13). The same file without the pin; the module's other settings are kept as they are.
      environment.etc."fwupd/fwupd.conf".source = lib.mkForce (
        (pkgs.formats.ini {
          listToValue = l: lib.concatStringsSep ";" (map (s: lib.generators.mkValueStringDefault { } s) l);
          mkKeyValue = lib.generators.mkKeyValueDefault { } "=";
        }).generate "fwupd.conf" (
          { fwupd = removeAttrs config.services.fwupd.daemonSettings [ "EspLocation" ]; }
          // lib.optionalAttrs (config.services.fwupd.uefiCapsuleSettings != { }) {
            uefi_capsule = config.services.fwupd.uefiCapsuleSettings;
          }
        )
      );
    })

    (lib.mkIf config.hardware.bluetooth.enable {
      # bluez's mpris-proxy runs in every Rime session on Fedora (globally enabled user unit; active on katana):
      # a Bluetooth headset's play/pause/next buttons reach the Shell's media controls through it.
      systemd.user.services.mpris-proxy.wantedBy = [ "default.target" ];
      # It once held a shutdown for 45 s on SIGTERM and stops in milliseconds otherwise
      # (bootc: files/system/units/10-rime-mpris-proxy-stop.conf).
      systemd.user.services.mpris-proxy.serviceConfig.TimeoutStopSec = "5s";
    })
  ]);
}
