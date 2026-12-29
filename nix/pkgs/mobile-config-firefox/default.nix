# Mobile Config for Firefox: the community layout that puts Firefox's address bar at the bottom of a narrow window.
#
# `autoconfig` is what a Firefox wrapper takes (programs.firefox.autoConfigFiles). Only the layout is used.
# Upstream's policies.json is not: it downloads an extension at first start and removes search engines, and Rime has
# Firefox policies of its own. nixpkgs' firefox-mobile applies that file and rejects the override programs.firefox
# makes, so it is not used here.
#
# rime.css and Rime.sys.mjs are Rime's look on top of it. They name parts of Firefox's own window, so look at them again
# when Firefox changes its toolbar.
{ lib, stdenvNoCC, fetchFromGitLab }:

stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "mobile-config-firefox";
  version = "5.5.2";

  src = fetchFromGitLab {
    domain = "gitlab.postmarketos.org";
    owner = "postmarketOS";
    repo = "mobile-config-firefox";
    tag = finalAttrs.version;
    hash = "sha256-XxOLkTyEYTfdK55dsfZOL8GguHv/6JdmAv2xwcoaxDY=";
  };

  outputs = [ "out" "autoconfig" ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/mobile-config-firefox
    cp -r src/modules/. src/themes $out/lib/mobile-config-firefox/
    cp ${./rime.css} $out/lib/mobile-config-firefox/themes/rime.css
    cp ${./Rime.sys.mjs} $out/lib/mobile-config-firefox/Rime.sys.mjs
    chmod -R u+w $out
    echo '@import "chrome://mobileconfigfirefox/content/themes/rime.css";' >> $out/lib/mobile-config-firefox/themes/release/main.css
    echo 'ChromeUtils.importESModule("chrome://mobileconfigfirefox/content/Rime.sys.mjs").Rime.init();' \
      >> $out/lib/mobile-config-firefox/boot.sys.mjs
    # A new tab is the start page, not a blank one. The extensions button shows once there is an extension; the menu has
    # the entry either way.
    substituteInPlace $out/lib/mobile-config-firefox/boot.sys.mjs \
      --replace-fail "'browser.newtabpage.enabled', false" "'browser.newtabpage.enabled', true" \
      --replace-fail "'extensions.unifiedExtensions.button.always_visible', true" "'extensions.unifiedExtensions.button.always_visible', false"
    substitute src/mobile-config-autoconfig.js $autoconfig \
      --replace-fail '"/usr/lib/mobile-config-firefox/chrome.manifest"' "\"$out/lib/mobile-config-firefox/chrome.manifest\""

    # Upstream's preferences, as defaults a user can change. The wrapper sets general.config.* itself. A line this
    # does not know stops the build, so an upgrade cannot bring a preference in unseen.
    grep -v -e '^//' -e '^$' -e "^pref('general.config\." src/mobile-config-prefs.js > prefs
    printf '%s\n' "pref('browser.uidensity', 2);" "pref('media.webrtc.camera.allow-pipewire', true);" | diff - prefs
    sed 's/^pref(/defaultPref(/' prefs >> $autoconfig
    runHook postInstall
  '';

  meta = {
    description = "Phone layout for Firefox";
    homepage = "https://gitlab.postmarketos.org/postmarketOS/mobile-config-firefox";
    license = lib.licenses.mpl20;
    platforms = lib.platforms.linux;
  };
})
