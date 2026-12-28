# Setting a system up (its /etc, accounts and links outside the store) once per system, not once per start.
#
# NixOS activates at every start, because it can't know what happened to the disk since. On a phone that is most of the
# time before systemd. All of what the snippets in `settled` do is on the disk and still there at the next start, so a
# start whose system has settled skips them. The other snippets, any that a later module adds among them, always run.
#
# A system has settled when a start of it activated without an error, reached multi-user.target and put its files on the
# disk. Every full activation takes the mark away first, so an update, a switch on the running phone or a power cut
# halfway leads to a full one at the next start. So does a changed host.toml, which rime-hostlayer apply reads. The mark
# holds its checksum, because a phone's clock can be wrong and file times with it.
#
# To make the next start a full one: rm /var/lib/rime/settled
{ config, lib, pkgs, ... }:

let
  mark = "/var/lib/rime/settled";
  # From the end of a full activation until the mark is written.
  done = "/run/rime-activated";

  settled = [
    "binsh" "etc" "rimeFhsPrograms" "rimeHostlayerApply" "rimeHostlayerSubidRestore" "rimeHostlayerSubidSave"
    "users" "usrbinenv"
  ];

  # As nixpkgs' activation-script.nix orders them. A dependency on a snippet that is left out is met.
  every = lib.mapAttrs (_: s: if lib.isString s then lib.noDepEntry s else s)
    (removeAttrs config.system.activationScripts ([ "script" ] ++ settled));
  texts = lib.textClosureList
    (lib.mapAttrs (_: s: s // { deps = lib.subtractLists settled s.deps; }) every)
    (lib.attrNames (lib.filterAttrs (_: s: s.text != "") every));

  # Takes the place of <system>/activate at a start. Its PATH is the full script's.
  activate = pkgs.writeText "rime-start-activate" ''
    #!${pkgs.runtimeShell}
    systemConfig=@out@
    wanted="$systemConfig $(${pkgs.coreutils}/bin/cksum 2> /dev/null < /var/lib/rime/host.toml)"
    read -r settled 2> /dev/null < ${mark} || settled=
    if [ "$settled" != "''${wanted% }" ]; then
      "$systemConfig/activate" && echo "''${wanted% }" > ${done}
      exit
    fi
    echo "this system has settled; skipping what is on the disk already"

    export PATH=${lib.makeBinPath (map lib.getBin (with pkgs; [ coreutils gnugrep findutils getent stdenv.cc.libc shadow util-linux ]))}
    umask 0022
    _status=0
    trap "_status=1" ERR
    ${lib.concatStringsSep "\n" (lib.filter (t: t != "") texts)}
    ln -sfn "$systemConfig" /run/current-system
    exit $_status
  '';
in
# Only where the system is started by the stage 2 script, as it is on a phone. With a ramdisk of NixOS's (the test VMs)
# something else activates.
lib.mkIf (!config.boot.initrd.enable) {
  # After nixpkgs has written activate. Every full activation, at a start or on the running phone, takes the mark away
  # before it changes anything.
  system.systemBuilderCommands = lib.mkAfter ''
    sed -i "/^systemConfig=/a ${pkgs.coreutils}/bin/rm -f ${mark} ${done}" $out/activate
    grep -q '/bin/rm -f ${mark}' $out/activate
    substitute ${activate} $out/start-activate --subst-var out
    chmod +x $out/start-activate
    substituteInPlace $out/init --replace-fail '$systemConfig/activate' '$systemConfig/start-activate'
  '';

  systemd.services.rime-settled = {
    description = "Remember that this system is set up";
    wantedBy = [ "multi-user.target" ];
    after = [ "multi-user.target" ];
    unitConfig.ConditionPathExists = done;
    serviceConfig.Type = "oneshot";
    path = [ pkgs.coreutils ];
    # The mark must never reach the disk before the files it speaks for.
    script = ''
      sync -f /etc
      mkdir -p ${dirOf mark}
      cp ${done} ${mark}.new
      sync ${mark}.new
      mv ${mark}.new ${mark}
      rm ${done}
    '';
  };
}
