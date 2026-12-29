# What starts the 7a's modem: OmaMobile's start scripts with Rime's paths, the shim, and Rime's own setup command.
#
# Google's two programs and everything that belongs to one phone stay outside the Nix store, in /var/lib/rime/modem:
#   root/             the programs' Android files (rime-mobile-provision firmware)
#   nv.sha256         checksums of the radio partitions, from the owner's backup
#   state/props.conf  the board's hardware id, which the modem's firmware hangs without
#
# tools are the packages that the scripts call. null makes a copy that takes them from PATH, for a phone test that comes
# without a new system; `lib` is then the folder that the copy will be in.
{ lib, runCommand, runtimeShell, coreutils, shellcheck-minimal, source, shim, tools, python3 ? null, libDir ? null }:

let
  standalone = tools == null;
  bash = if standalone then "/usr/bin/env bash" else runtimeShell;
  python = if standalone then "/usr/bin/env python3" else lib.getExe python3;
  # The phone's programs run from a chroot with Android's PATH, so chroot itself is looked up here.
  chroot = if standalone then "$(command -v chroot)" else "${coreutils}/bin/chroot";
in
runCommand "rime-modem" {
  nativeBuildInputs = [ shellcheck-minimal ];
  passthru = { inherit source shim; };
  meta.license = lib.licenses.mit;
} ''
  dir=$out/lib/rime-modem
  lib=${if libDir == null then "$dir" else libDir}
  upstream=${source}/packages
  mkdir -p $dir/profiles $dir/modem
  cp $upstream/omamobile-modem/lib/omamobile-modem-{start,cp,nv-overlay,sleep-policy} $upstream/omamobile-gnss/lib/omamobile-vendor-chroot $dir
  cp $upstream/omamobile-modem/profiles/modem.conf $dir/profiles
  cp $upstream/omamobile-modem/modem/props.conf $dir/modem
  cp ${shim}/lib/omamobile-fp-shim.so $dir
  cp ${./rime-modem-setup.sh} $dir/rime-modem-setup
  chmod -R u+w $dir
  cd $dir

  # Each of these has to change something, so an update of the source can't lose one quietly.
  substituteInPlace omamobile-modem-start \
    --replace-fail 'LIB=/usr/lib/omamobile-vendor' "LIB=$lib" \
    --replace-fail '$LIB/modem/root}' '/var/lib/rime/modem/root}' \
    --replace-fail 'MODEM_NV_SUMS:-/etc/omamobile/modem-nv.sha256' 'MODEM_NV_SUMS:-/var/lib/rime/modem/nv.sha256' \
    --replace-fail 'MODEM_PROPS:-/var/lib/omamobile-vendor/modem/props.conf' 'MODEM_PROPS:-/var/lib/rime/modem/state/props.conf' \
    --replace-fail 'LATCH:-/var/lib/omamobile/modem-bringup-started' 'LATCH:-/var/lib/rime/modem/bringup-started' \
    --replace-fail 'UP_MARK:-/var/lib/omamobile/modem-up' 'UP_MARK:-/var/lib/rime/modem/up' \
    --replace-fail 'HOLD:-/etc/omamobile/modem-hold' 'HOLD:-/var/lib/rime/modem/hold' \
    --replace-fail 'RESTART:-/var/lib/omamobile/deliberate-restart' 'RESTART:-/var/lib/rime/modem/deliberate-restart' \
    --replace-fail 'LINK_CONFIG=/usr/lib/omamobile-modem/link.conf' "LINK_CONFIG=$lib/link.conf" \
    --replace-fail 'INHIBITOR=omamobile-modem' 'INHIBITOR=rime-modem' \
    --replace-fail 'omamobile-modem-inhibit' 'rime-modem-inhibit'
  # `unshare` keeps SIGTERM to itself unless told to pass it on. Then every stop waits for systemd's timeout.
  substituteInPlace omamobile-vendor-chroot \
    --replace-fail ':-/usr/lib/omamobile-vendor}' ":-$lib}" \
    --replace-fail 'IMAGE=$LIB/$PROFILE/root' 'IMAGE=/var/lib/rime/$PROFILE/root' \
    --replace-fail 'STATE=/var/lib/omamobile-vendor/$PROFILE' 'STATE=/var/lib/rime/$PROFILE/state' \
    --replace-fail '$(PATH=/usr/bin:/bin:/usr/sbin:/sbin command -v chroot || true)' '${chroot}' \
    --replace-fail '--fork --kill-child' '--fork --forward-signals --kill-child'
  substituteInPlace profiles/modem.conf \
    --replace-fail 'STATE=/var/lib/omamobile-vendor/modem' 'STATE=/var/lib/rime/modem/state' \
    --replace-fail ':-/etc/omamobile/modem-nv.sha256' ':-/var/lib/rime/modem/nv.sha256' \
    --replace-fail ':-/usr/lib/omamobile-vendor/' ":-$lib/"
  substituteInPlace omamobile-modem-cp --replace-fail '/var/log/omamobile/modem-crashes.log' '/var/lib/rime/modem/crashes.log'
  substituteInPlace omamobile-modem-nv-overlay \
    --replace-fail /var/lib/omamobile/modem-nv-overlay /var/lib/rime/modem/nv-overlay \
    --replace-fail /etc/omamobile/modem-nv-overlay-enable /var/lib/rime/modem/nv-overlay-enable \
    --replace-fail /etc/omamobile/modem-nv.sha256 /var/lib/rime/modem/nv.sha256
  substituteInPlace omamobile-modem-sleep-policy \
    --replace-fail '/usr/lib/omamobile-modem/' "$lib/" --replace-fail '/etc/omamobile/' '/var/lib/rime/modem/'
  substituteInPlace modem/props.conf --replace-fail 'ro.hardware=cheetah' 'ro.hardware=lynx'

  for script in omamobile-modem-start omamobile-vendor-chroot omamobile-modem-sleep-policy rime-modem-setup; do
    sed -i '1s|^#!.*|#!${bash}|' $script
    ${lib.optionalString (!standalone) ''
      sed -i '2i export PATH=${lib.makeBinPath (lib.optionals (!standalone) tools)}' $script
    ''}
  done
  sed -i '1s|^#!.*|#!${python}|' omamobile-modem-cp omamobile-modem-nv-overlay
  chmod 755 omamobile-* rime-modem-setup

  # Comments apart, no path of the source's own system may be left.
  if grep -nE '^[^#]*(/usr/lib|/usr/bin/[a-df-z]|/etc/omamobile|/var/lib/omamobile|/var/log/omamobile)' -r . --exclude='*.so'; then
    echo "a path was not changed"; exit 1
  fi
  shellcheck -S warning -e SC1090,SC1091,SC2034 omamobile-modem-start omamobile-vendor-chroot rime-modem-setup

  mkdir -p $out/bin
  ln -s $dir/rime-modem-setup $out/bin/rime-modem-setup
''
