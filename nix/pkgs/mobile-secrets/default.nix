# Secrets, whose first screen says what the phone calls it.
{ gnome-secrets }:

gnome-secrets.overrideAttrs (old: {
  postPatch = (old.postPatch or "") + ''
    substituteInPlace data/gtk/welcome_page.ui --replace-fail '>Secure Secrets<' '>Passwords<' \
      --replace-fail '>Create or import a new Keepass safe<' '>Make a new safe, or open a KeePass one<'
  '';
})
