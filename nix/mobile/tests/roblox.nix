# mobile-roblox: what the Roblox package accepts, keeps and refuses. The apps here are made and signed by this check:
# no Roblox code, no display and no GPU, so it cannot see Roblox itself start.
{ pkgs, self }:

let
  package = pkgs.callPackage ../roblox/package.nix { };
  arm = pkgs.stdenv.hostPlatform.isAarch64;
  abi = if arm then "arm64-v8a" else "x86_64";
  split = if arm then "split_config.arm64_v8a.apk" else "split_config.x86_64.apk";
  # The certificate the test build of the launcher trusts instead of Roblox's.
  signer = pkgs.runCommand "test-signer" { nativeBuildInputs = [ pkgs.openssl ]; } ''
    mkdir $out; cd $out
    for name in roblox other; do
      openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out $name.pem -days 3650 -subj "/CN=$name"
      openssl pkcs8 -topk8 -nocrypt -outform DER -in key.pem -out $name.pk8
    done
    openssl x509 -in roblox.pem -outform DER | sha256sum | cut -d' ' -f1 > digest
  '';
  # The launcher alone, with a stand-in for the client that prints what it was given.
  probe = package.overrideAttrs (old: {
    pname = "rime-roblox-probe";
    inherit (package) cargoDeps;
    postPatch = old.postPatch + ''
      list=packaging/trust/roblox-signing-certificates.json
      grep -q 44932ea35a17a267372d71b54d1a0cb3da0dca5113e94406ae2fe18090ba1477 $list
      sed -i "s/44932ea35a17a267372d71b54d1a0cb3da0dca5113e94406ae2fe18090ba1477/$(cat ${signer}/digest)/" $list
    '';
    cargoBuildFlags = [ "-p" "cordial-update" "--bin" "rime-roblox" ];
    buildFeatures = [ ];
    cargoBuildFeatures = [ ];
    postInstall = ''
      mkdir -p $out/libexec
      cat > $out/libexec/cordial-run <<'EOF'
      #!${pkgs.runtimeShell}
      printf 'arg %s\n' "$@"
      env | grep '^CORDIAL_' | sort
      exit "''${CLIENT_EXIT:-0}"
      EOF
      chmod +x $out/libexec/cordial-run
    '';
  });
in
pkgs.runCommand "rime-mobile-roblox"
  { nativeBuildInputs = [ pkgs.apksigner pkgs.desktop-file-utils pkgs.zip ]; }
  ''
    fail() { echo "FAIL: $*"; exit 1; }
    export HOME=$PWD/home XDG_RUNTIME_DIR=$PWD; mkdir home
    unset XDG_DATA_HOME
    store=$HOME/.local/share/cordial/builds
    client=${package}/libexec/cordial-run

    # An app in two files, as Google Play installs it: $1 = folder, $2 = version, $3 = who signs it.
    app() {
      mkdir -p $1 tree/lib/${abi}
      echo base > tree/resources.arsc
      printf 'noise\0%s\0noise' "$2" > tree/lib/${abi}/libroblox.so
      (cd tree; rm -f ../base.zip ../split.zip; zip -q ../base.zip resources.arsc; zip -q -r ../split.zip lib)
      for half in base.zip:base.apk split.zip:${split}; do
        apksigner sign --key ${signer}/$3.pk8 --cert ${signer}/$3.pem --min-sdk-version 26 \
          --out $1/''${half#*:} ''${half%%:*}
      done
    }
    app old 2.740.0.900 roblox
    app new 2.741.0.905 roblox
    app forged 2.742.0.901 other

    echo "== the shipped launcher takes only Roblox's own signature"
    run=${pkgs.lib.getExe package}
    # Cordial lets a variable name another list of signers. Here it must not.
    printf '{"certificates":[{"sha256":"%s"}]}' "$(cat ${signer}/digest)" > trust.json
    if CORDIAL_TRUSTED_CERTIFICATES=$PWD/trust.json $run import new > log 2>&1; then fail "took an app Roblox didn't sign"; fi
    cat log
    grep -i sign log > /dev/null || fail "refused, but not for the signature"
    if $run version 2> log; then fail "a refused app was kept"; fi

    echo "== adding, replacing and opening"
    run=${pkgs.lib.getExe probe}
    if $run import forged > log 2>&1; then fail "took a forged app"; fi
    grep -i sign log > /dev/null || { cat log; fail "refused, but not for the signature"; }
    (cd old; zip -q ../old.apks base.apk ${split})
    $run import old.apks | grep -Fx 'Roblox 2.740.0.900'
    $run import new/base.apk | grep -Fx 'Roblox 2.741.0.905'
    [ "$($run version)" = 2.741.0.905 ] || fail "not the newest"
    [ ! -e $store/2.740.0.900 ] || fail "the old version was kept"
    # An older version can't be brought back to play on.
    $run import old > /dev/null
    [ "$($run version)" = 2.741.0.905 ] || fail "went back to an old version"
    if find $HOME -name 'roblox-import-*' | grep .; then fail "left unpacked files behind"; fi

    CORDIAL_DEVICE_PROFILE=pc-windows-11 CORDIAL_FLAGS=x $run 'roblox://placeId=1' > log
    cat log
    grep -Fx "arg $store/2.741.0.905" log > /dev/null
    grep -Fx 'arg roblox://placeId=1' log > /dev/null
    [ "$(grep '^CORDIAL_' log)" = CORDIAL_PRESENT_MODE=fifo ] || fail "a Cordial variable got through"
    for bad in https://example.org/ --headless 'x roblox://'; do
      if $run "$bad" > log 2>&1; then fail "accepted $bad"; fi
      grep -F usage log > /dev/null
    done

    echo "== the shipped client"
    for option in --flag-overrides --client-settings --check-overlays --guest-arm64; do
      if $client --lib-dir . $option x > log 2>&1; then fail "took $option"; fi
      grep -F -- "$option is not in Rime's build" log > /dev/null || { cat log; fail "$option"; }
    done
    # A variable that moves Cordial's files does nothing.
    CORDIAL_PROFILE_ROOT=$PWD/elsewhere $client --lib-dir $PWD/old --profile default > log 2>&1 || true
    [ ! -e elsewhere ] || fail "a Cordial variable reached the client"
    [ -d $HOME/.local/share/cordial/profiles/default ] || { cat log; find $HOME; fail "no profile"; }
    # The setting Cordial adds to Roblox's own by default, and a device it is not.
    for gone in FFlagUserLaunchedWithBloxstrap 'Windows 11 PC' GooglePlayStore; do
      if grep -aF "$gone" ${package}/libexec/.cordial-run-wrapped > /dev/null; then fail "still holds $gone"; fi
    done

    # Built from source, and with none of Roblox's.
    if find ${package} -name 'libroblox*' -o -name '*.apk' | grep .; then fail "Roblox files in the package"; fi
    [ "$(ls -A ${package}/bin | grep -v wrapped)" = rime-roblox ] || fail "more programs than the launcher"
    desktop-file-validate ${package}/share/applications/rime-roblox.desktop
    touch $out
  ''
