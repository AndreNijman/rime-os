# Other desktops (docs/nixos/desktops.md §8.1).
#
#   desktops-eval   Evaluation only (no system is built): every release variant (nix/release/variants.nix, 48 with the
#                   three desktops in any combination and the gaming sets' anti-cheat twins) evaluates to a toplevel,
#                   with these facts read from its configuration:
#                     - no power-profiles-daemon and no system76-power: neither enabled nor in any package list
#                       (system.path, D-Bus, systemd), so rimed is the only owner of the PowerProfiles API (D6);
#                     - Rime's session-only environment (qt6ct, the Electron hint) is not in /etc/set-environment (D7),
#                       and no variant has a QT_QPA_PLATFORMTHEME there at all: COSMIC's qt5ct is set by COSMIC's
#                       session (nix/desktops), so Plasma and GNOME beside it are not themed with it;
#                     - programs.ssh.askPassword has a value (GNOME and Plasma together both define it at mkDefault);
#                     - the rime-apps profile `rime install` writes is in environment.profiles, and every profile's bin
#                       directory is on /etc/set-environment's PATH (the login shell every session starts from) and on
#                       environment.d's (the user manager's); the PATH Rime's Hyprland and labwc sessions set is the
#                       wrappers then every profile, in order; no session's wrapper (Rime's four, GNOME's, COSMIC's)
#                       sets a PATH of its own (Plasma's session file runs startplasma-wayland directly);
#                     - each enabled desktop's sessionIds are in the display manager's session set, and Rime's
#                       own sessions are still there;
#                     - each carries exactly the desktops its name says;
#                     - kernel, initrd and kernel parameters are plain's (a desktop never changes how the machine boots,
#                       so installing one never needs a restart for that reason, §3.5);
#                     - the blueman autostart override (NotShowIn GNOME/KDE/COSMIC) is in every system with
#                       blueman, the kwallet-pam override, kwalletrc (secrets API off) and no pam_kwallet in
#                       `login` (greetd's stack) in every KDE system, and
#                       COSMIC's system76-scheduler is off, its Initial Setup is Rime's build (it does not turn
#                       the screen reader on, desktops.md §12.9), and its settings daemon is Rime's build (a logout's
#                       SIGTERM ends it, desktops.md §12.19);
#                     - no desktop's app store (GNOME Software, Discover, COSMIC Store) is installed (D15);
#                     - in every KDE system Baloo's indexing default is off (/etc/xdg/baloofilerc); no system
#                       installs Merkuro (its tray widget started Akonadi at login), and no other system carries
#                       the file (desktops.md §12.14);
#                     - in every GNOME system, kimpanel is the build for its GNOME Shell and is enabled, and the dconf
#                       defaults name Rime's wallpaper; in every COSMIC system, cosmic-bg's dark and light entries name it
#                       (desktops.md §12.12), with any other desktops on beside them;
#                     - Rime's look (desktops.md §12.17, nix/desktops/look.nix) only where its desktop is: GNOME's dconf
#                       defaults (dark, the accent, the cursor), Plasma's kdeglobals (Rime's global theme, Rime Blue)
#                       and global theme package, COSMIC's Rime-accented theme package; none of them in a variant
#                       without that desktop;
#                     - the accent is one colour everywhere: look.nix's (read from the brand palette) equals the
#                       greeter's Drift mark in the built greeter (rime-ridge-files' shell.qml) and Rime Shell's
#                       (RimeMark.qml brandAccent, in the rime-shell input this flake is locked to), and Plasma's
#                       AccentColor is that colour; the cursor equals the one Rime's Hyprland session exports;
#                     - Num Lock on when GNOME, Plasma and COSMIC start (desktops.md §12.18), each only with its desktop.
#
# Mutants (desktops-eval.mutants.<name>; each must FAIL), evaluated on plain and plain-cosmic only:
#   unpatched-logout   nixpkgs' cosmic-settings-daemon, without Rime's logout patch
{ pkgs, self }:
let
  lib = pkgs.lib;
  variants = import ../release/variants.nix { inherit self lib; };
  table = import ../desktops;
  ids = lib.attrNames table;
  forbidden = [ "power-profiles-daemon" "system76-power" ];
  appStores = [ "gnome-software" "discover" "cosmic-store" ]; # D15: Rime installs apps
  nameOf = p: p.pname or (builtins.parseDrvName (p.name or "")).name;
  look = import ../desktops/look.nix;

  # withSystem, not system: all 48 configurations would otherwise stay in memory at once (variants.nix). deepSeq: the
  # facts hold nothing of the configuration once forced.
  facts = extra: name: v: v.withSystem (s0:
    let
      s = if extra == null then s0 else s0.extendModules { modules = [ extra ]; };
      f = facts' name v s;
    in
    builtins.deepSeq f f);
  facts' = name: v: s:
    let
      c = s.config;
      pkgsIn = l: lib.filter (n: lib.elem n forbidden) (map nameOf l);
      vars = c.environment.variables;
      setEnv = c.system.build.setEnvironment.text;
      d = n: builtins.unsafeDiscardStringContext n;
    in
    {
      toplevel = d c.system.build.toplevel.drvPath;
      desktops = lib.filter (id: c.rime.desktops.${id}.enable) ids;
      wanted = lib.filter (id: lib.elem id v.selected) ids;
      ppd = c.services.power-profiles-daemon.enable;
      system76Power = c.hardware.system76.power-daemon.enable;
      system76Scheduler = c.services.system76-scheduler.enable;
      # One entry per cosmic-initial-setup in the system's packages: true when it is Rime's patched build.
      cosmicSetup = map (p: p.passthru.rimeScreenReaderPatch or false)
        (lib.filter (p: nameOf p == "cosmic-initial-setup") c.environment.systemPackages);
      # The same for cosmic-settings-daemon: true when it carries Rime's logout patch (desktops.md §12.19).
      cosmicSettingsDaemon = map (p: p.passthru.rimeLogoutPatch or false)
        (lib.filter (p: nameOf p == "cosmic-settings-daemon") c.environment.systemPackages);
      forbiddenPackages = {
        systemPath = pkgsIn c.environment.systemPackages;
        dbus = pkgsIn c.services.dbus.packages;
        systemd = pkgsIn c.systemd.packages;
      };
      appStores = lib.filter (n: lib.elem n appStores) (map nameOf c.environment.systemPackages);
      qtTheme = vars.QT_QPA_PLATFORMTHEME or null;
      setEnvHasQt6ct = lib.hasInfix "qt6ct" setEnv;
      setEnvHasQtTheme = lib.hasInfix "QT_QPA_PLATFORMTHEME" setEnv;
      setEnvHasElectronHint = lib.hasInfix "ELECTRON_OZONE_PLATFORM_HINT" setEnv;
      # Where an app `rime install` put in the rime-apps profile is found (packages-catalogue.nix): every login's PATH,
      # the user manager's, and the PATH Rime's Hyprland and labwc sessions set; no session's wrapper sets one.
      profiles = c.environment.profiles;
      wrapperDir = c.security.wrapperDir;
      setEnvPath = lib.filter (l: lib.hasPrefix "export PATH=" l) (lib.splitString "\n" setEnv);
      systemdPath = c.environment.etc."environment.d/50-systemd-path.conf".text;
      rimeSessionPath = c.system.build.rimeSessionPath;
      sessionWrappers = lib.concatMap (p: map (w: { name = d w.name; text = w.text; }) (p.passthru.sessionWrappers or [ ]))
        c.services.displayManager.sessionPackages;
      askPassword = let r = builtins.tryEval (builtins.seq c.programs.ssh.askPassword c.programs.ssh.askPassword);
        in if r.success then d r.value else null;
      sessionPackages = map nameOf c.services.displayManager.sessionPackages;
      sessions = c.services.displayManager.sessionData.sessionNames;
      wantSessions = lib.concatMap (id: table.${id}.sessionIds) (lib.filter (id: c.rime.desktops.${id}.enable) ids);
      kernel = d c.system.build.kernel.drvPath;
      initrd = d c.system.build.initialRamdisk.drvPath;
      kernelParams = c.boot.kernelParams;
      blueman = c.services.blueman.enable;
      bluemanOverride = c.environment.etc ? "xdg/autostart/blueman.desktop";
      kwalletOverride = c.environment.etc ? "xdg/autostart/pam_kwallet_init.desktop";
      kwalletrc = c.environment.etc."xdg/kwalletrc".text or null;
      baloofilerc = c.environment.etc."xdg/baloofilerc".text or null;
      merkuro = c.programs.kde-pim.merkuro;
      merkuroPackages = lib.filter (n: n == "merkuro") (map nameOf c.environment.systemPackages);
      pushCondition = c.systemd.user.services.kunifiedpush-distributor.unitConfig.ConditionEnvironment or null;
      pushDropin = c.systemd.user.services.kunifiedpush-distributor.overrideStrategy or null;
      loginKwallet = c.security.pam.services.login.kwallet.enable;
      greetd = c.services.greetd.enable;
      updateUnitRestartIfChanged = c.systemd.services.rime-update.restartIfChanged;
      updateUnitStopOnRemoval = c.systemd.services.rime-update.unitConfig.X-StopOnRemoval or true;
      # GNOME's input-method panel and wallpaper, and COSMIC's wallpaper (nix/desktops; desktops.md §12.12): read
      # here so they are known to hold with every other desktop on beside them.
      # (org/gnome/desktop/interface is dconfInterface below, its GVariant values made plain for JSON.)
      dconfDefaults = removeAttrs (lib.foldl' lib.recursiveUpdate { } (map (db: db.settings or { }) c.programs.dconf.profiles.user.databases))
        [ "org/gnome/desktop/interface" ];
      kimpanels = map (p: d p.drvPath) (lib.filter (p: lib.hasPrefix "gnome-shell-extension-kimpanel" (p.name or "")) c.environment.systemPackages);
      kimpanelForShell = d s.pkgs."gnome${lib.versions.major s.pkgs.gnome-shell.version}Extensions"."kimpanel@kde.org".drvPath;
      cosmicBackgrounds = map (p: [ (p.destination or null) (p.text or null) ]) (lib.filter (p: (p.name or "") == "all") c.environment.systemPackages);
      # Rime's look (nix/desktops/look.nix).
      dconfInterface = lib.mapAttrs (_: x: if builtins.isAttrs x then x.value else x)
        (lib.foldl' lib.recursiveUpdate { } (map (db: db.settings."org/gnome/desktop/interface" or { }) c.programs.dconf.profiles.user.databases));
      kdeglobals = c.environment.etc."xdg/kdeglobals".text or null;
      # Num Lock on at the desktop's start (desktops.md §12.18).
      kcminputrc = c.environment.etc."xdg/kcminputrc".text or null;
      cosmicKeyboard = map (p: p.text or null) (lib.filter (p: (p.name or "") == "keyboard_config") c.environment.systemPackages);
      lookPackages = lib.filter (n: lib.elem n [ "rime-plasma-look" "rime-cosmic-theme" ]) (map nameOf c.environment.systemPackages);
      otherDisplayManagers = lib.filter (x: x) [
        c.services.displayManager.gdm.enable
        c.services.displayManager.sddm.enable
        c.services.displayManager.cosmic-greeter.enable # no `or false`: a renamed option fails evaluation
      ];
    };

  input = extra: pkgs.writeText "desktops-eval.json" (builtins.toJSON {
    inherit ids look;
    anticheatOffered = (import ../catalogue/catalogue.nix).features.anticheat.offered;
    subset = extra != null;
    variants = lib.mapAttrs (facts extra)
      (if extra == null then variants else lib.filterAttrs (n: _: lib.elem n [ "plain" "plain-cosmic" ]) variants);
  });

  mutants = {
    unpatched-logout = { lib, ... }: {
      nixpkgs.overlays = lib.mkAfter [
        (_final: prev: { cosmic-settings-daemon = prev.cosmic-settings-daemon.passthru.unpatched; })
      ];
    };
  };

  # The places Rime's accent and cursor are written down outside look.nix: the built greeter, Rime Shell's mark, and
  # Rime's Hyprland session.
  sources = pkgs.writeText "desktops-eval-sources.json" (builtins.toJSON {
    greeter = "${pkgs.rime.rime-ridge-files}/share/rime-greet/shell.qml";
    shell = "${self.inputs.rime-shell}/src/components/RimeMark.qml";
    session = "${../../files/desktop/hypr/rime/session.lua}";
  });

  evalCheck = extra: pkgs.runCommand "rime-desktops-eval" { nativeBuildInputs = [ pkgs.python3 ]; } ''
    python3 -I ${./desktops-eval-check.py} ${input extra} ${sources} | tee $out
  '';
in
{
  desktops-eval = evalCheck null // { mutants = lib.mapAttrs (_: evalCheck) mutants; };
}
