# The PIN also opens the user's keyring, where Mail and other apps keep their passwords.
#
# The session starts with no password, so the lock screen is the first to have one. It asks the PAM service system-auth,
# as the user. nixpkgs' own keyring rule runs whether or not the password was right, and the keyring takes the first
# password it is given as its own: one mistyped PIN on a new phone would lock it for good. So here a wrong PIN ends the
# check, and the keyring comes after a right one.
{ config, lib, pkgs, ... }:

let
  inherit (config.security.pam) services;
  keyring = after: settings: {
    inherit settings;
    order = after.order + 10;
    control = "optional"; # a broken keyring must not keep anyone out of the phone
    modulePath = "${pkgs.gnome-keyring}/lib/security/pam_gnome_keyring.so";
  };
in
{
  # On a new phone the keyring daemon is running before the first PIN, because something asks for it over D-Bus. The
  # keyring that PIN makes was then never put on D-Bus, and nothing could save a password until the daemon restarted.
  # A login that brings its own password starts the daemon with it, so a PC never gets there. Nothing sent upstream.
  nixpkgs.overlays = [
    (_final: prev: {
      gnome-keyring = prev.gnome-keyring.overrideAttrs (o: {
        patches = (o.patches or [ ]) ++ [ ./gnome-keyring-first-pin.patch ];
      });
    })
  ];

  security.pam.services = {
    system-auth.rules.auth = {
      unix.control = lib.mkForce "requisite";
      # It caught what fell past `sufficient`. Without pam_unix it must still refuse: the keyring's yes is no answer.
      deny.enable = lib.mkForce (!services.system-auth.unixAuth);
      keyring = keyring services.system-auth.rules.auth.unix { auto_start = true; };
    };
    # A new PIN is the keyring's new password too.
    passwd.rules.password = {
      unix.control = lib.mkForce "requisite";
      keyring = keyring services.passwd.rules.password.unix { use_authtok = true; };
    };
  };
}
