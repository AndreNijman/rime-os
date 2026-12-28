# Geary under the name the phone gives it, Mail. GTK 3 calls a window after the program, "geary", and the phone's shell
# looks for a launcher called that and finds none. The name it gives itself in the mail it sends and on its About page
# stays as it was.
{ geary }:

geary.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./welcome.patch ]; # its first screen in one centred column
  postPatch = (old.postPatch or "") + ''
    substituteInPlace src/client/application/application-client.vala \
      --replace-fail 'Environment.set_application_name(NAME);' 'Environment.set_application_name("Mail"); Environment.set_prgname(APP_ID);'
    substituteInPlace src/client/composer/composer-widget.vala \
      --replace-fail 'Environment.get_prgname() + "/"' '"geary/"'
    find src/client -name '*.vala' -exec sed -i '/COPYRIGHT\|WEBSITE/!s/\(_("[^"]*\)Geary/\1Mail/' {} +
    sed -i 's/from Geary</from Mail</' ui/accounts_editor_edit_pane.ui
  '';
})
