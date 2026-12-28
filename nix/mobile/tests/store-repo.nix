# Two builds of a small Flatpak repository with one runtime and one app, signed as Flathub's is: Flatpak installs
# nothing unsigned for anyone but root. $out/1 and $out/2 (a newer commit), and $out/key, the key both are signed with.
{ pkgs, arch }:

let
  about = pkgs.writeText "org.rime.TestHello.xml" ''
    <?xml version="1.0" encoding="UTF-8"?>
    <components version="0.8" origin="flatpak"><component type="desktop-application">
      <id>org.rime.TestHello</id><name>Test Hello</name><summary>Greets the phone</summary>
      <description><p>Says one line.</p></description>
      <icon type="cached" width="128" height="128">org.rime.TestHello.png</icon>
      <requires><display_length compare="ge">360</display_length></requires><supports><control>touch</control></supports>
      <project_license>MIT</project_license><releases><release version="@n@.0" timestamp="1788220800"/></releases>
    </component></components>
  '';
in
pkgs.runCommand "rime-test-store-repo" { nativeBuildInputs = [ pkgs.flatpak pkgs.ostree pkgs.gnupg pkgs.gzip ]; } ''
  export HOME=$TMPDIR GNUPGHOME=$TMPDIR/gpg
  mkdir -m 700 $GNUPGHOME
  gpg --batch --passphrase "" --quick-gen-key test@example.org rsa2048 sign never
  key=$(gpg --list-keys --with-colons | sed -n 's/^fpr:*\([^:]*\):$/\1/p' | head -n 1)
  mkdir $out
  gpg --export > $out/key

  rt=$TMPDIR/runtime app=$TMPDIR/app
  mkdir -p $rt/usr/bin $rt/files $app/files/bin $app/files/share/app-info/{xmls,icons/flatpak/128x128} $app/export/share/applications
  cp ${pkgs.busybox-sandbox-shell}/bin/busybox $rt/usr/bin/sh
  printf '[Runtime]\nname=org.rime.TestPlatform\nruntime=org.rime.TestPlatform/${arch}/1\nsdk=org.rime.TestPlatform/${arch}/1\n' > $rt/metadata
  printf '[Application]\nname=org.rime.TestHello\nruntime=org.rime.TestPlatform/${arch}/1\nsdk=org.rime.TestPlatform/${arch}/1\ncommand=hello\n\n[Context]\nshared=network;\nfilesystems=xdg-music;\n' > $app/metadata
  printf '[Desktop Entry]\nType=Application\nName=Test Hello\nExec=hello\nIcon=org.rime.TestHello\n' > $app/export/share/applications/org.rime.TestHello.desktop
  cp ${./store-icon.png} $app/files/share/app-info/icons/flatpak/128x128/org.rime.TestHello.png

  for n in 1 2; do
    printf '#!/bin/sh\necho hello from build %s\n' $n > $app/files/bin/hello
    chmod +x $app/files/bin/hello
    sed s/@n@/$n/ ${about} | gzip -c > $app/files/share/app-info/xmls/org.rime.TestHello.xml.gz
    sign="--gpg-sign=$key --gpg-homedir=$GNUPGHOME"
    flatpak build-export --runtime --arch=${arch} --disable-fsync --no-update-summary $sign $out/$n $rt 1
    flatpak build-export --arch=${arch} --disable-fsync --no-update-summary $sign $out/$n $app stable
    flatpak build-update-repo $sign $out/$n
    ostree --repo=$out/$n refs
    ostree --repo=$out/$n refs | grep -x appstream2/${arch} > /dev/null
  done
''
