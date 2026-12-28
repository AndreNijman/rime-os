# Geary under its own name. GTK 3 calls a window after the program, "geary", and the phone's shell looks for a launcher
# called that and finds none. The name it gives itself in the mail it sends stays as it was.
{ geary }:

geary.overrideAttrs (old: {
  postPatch = (old.postPatch or "") + ''
    substituteInPlace src/client/application/application-client.vala \
      --replace-fail 'Environment.set_application_name(NAME);' 'Environment.set_application_name(NAME); Environment.set_prgname(APP_ID);'
    substituteInPlace src/client/composer/composer-widget.vala \
      --replace-fail 'Environment.get_prgname() + "/"' '"geary/"'
  '';
})
