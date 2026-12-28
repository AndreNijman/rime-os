# The two things an image cannot carry and a new phone needs at once: its owner's account, and a way in over USB.
#
# The account. rime-mobile-set-owner (./set_owner.py) puts a name, a password hash and ssh keys into a root image on the
# owner's computer, just before it is flashed. The first start makes the account from them and removes them.
#
# USB. The ramdisk (nix/mobile/stage1) has made a network interface, usb0, and a serial port, ttyGS0. usb0 gets
# 172.16.42.1; the computer takes any other address in 172.16.42.0/24. ssh takes keys only, and the serial port asks for
# the account's password.
{ pkgs, ... }:

let
  owner = "/var/lib/rime-mobile-owner";
in
{
  systemd.services.rime-mobile-owner = {
    description = "Make the phone owner's account";
    wantedBy = [ "multi-user.target" ];
    before = [ "systemd-user-sessions.service" "sshd.service" "rime-phone.service" ];
    unitConfig.ConditionPathExists = "${owner}/name";
    path = [ pkgs.shadow pkgs.getent pkgs.coreutils ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      name=$(cat ${owner}/name)
      if ! getent passwd 1000 > /dev/null; then
        groups=""
        # The ones the installer gives an owner on a PC.
        for g in wheel networkmanager video audio input; do
          getent group "$g" > /dev/null && groups="$groups,$g"
        done
        shell=/run/current-system/sw/bin/zsh
        [ -x "$shell" ] || shell=/run/current-system/sw/bin/bash
        useradd -m -u 1000 -G "''${groups#,}" -s "$shell" "$name"
      fi
      # Each step can run again, so a phone that loses power here finishes on its next start.
      [ "$(id -u "$name")" = 1000 ]
      echo "$name:$(cat ${owner}/password-hash)" | chpasswd -e
      home=$(getent passwd "$name" | cut -d: -f6)
      if [ -s ${owner}/authorized_keys ]; then
        install -d -m 700 -o "$name" -g "$(id -g "$name")" "$home/.ssh"
        install -m 600 -o "$name" -g "$(id -g "$name")" ${owner}/authorized_keys "$home/.ssh/authorized_keys"
      fi
      sync
      rm -r ${owner}
    '';
  };

  networking.networkmanager.ensureProfiles.profiles.rime-usb = {
    connection = {
      id = "Computer over USB";
      type = "ethernet";
      interface-name = "usb0";
      autoconnect-priority = 100;
    };
    ipv4 = {
      method = "manual";
      address1 = "172.16.42.1/24";
      # The computer is not a way to the internet.
      never-default = true;
    };
    ipv6.method = "link-local";
  };

  # Without this NetworkManager makes a profile of its own for usb0 before it has read the one above, and the phone stays
  # out of reach for 45 s while that one asks for an address nobody gives out.
  networking.networkmanager.settings.main.no-auto-default = "interface-name:usb0";

  # NetworkManager's own rules leave the device end of a USB cable alone.
  # The port's login starts only when the port exists: a unit wanted at every start would hold it up for 90 s without one.
  services.udev.extraRules = ''
    SUBSYSTEM=="net", ENV{DEVTYPE}=="gadget", ENV{NM_UNMANAGED}="0"
    SUBSYSTEM=="tty", KERNEL=="ttyGS0", TAG+="systemd", ENV{SYSTEMD_WANTS}+="rime-usb-login.service"
  '';

  # Not serial-getty@: systemd resets that unit's terminal itself, under the lock PID 1 also takes to start anything on a
  # terminal. With no computer on the cable a write to this port never ends, and PID 1 then waits for ever. Here
  # systemd leaves the port alone, and only agetty waits.
  systemd.services.rime-usb-login = {
    description = "Login on the USB serial port";
    after = [ "systemd-user-sessions.service" "rime-mobile-owner.service" ];
    serviceConfig = {
      ExecStart = "${pkgs.util-linux}/bin/agetty --login-program ${pkgs.shadow}/bin/login --keep-baud ttyGS0 115200 vt220";
      StandardInput = "null";
      StandardOutput = "journal";
      UtmpIdentifier = "ttyGS0";
      Restart = "always";
      RestartSec = 1;
      # As serial-getty@ has it.
      KillMode = "process";
      TimeoutStopSec = 5;
      IgnoreSIGPIPE = false;
      SendSIGHUP = true;
    };
    restartIfChanged = false;
  };
}
