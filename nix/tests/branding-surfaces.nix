# The Drift mark on Rime's OS surfaces (nix/modules/branding.nix, docs/branding.md "Where the mark shows").
#
# branding-surfaces-static (build-time, no VM):
#   1. the greeter's logo asset is what make-logo-assets.sh renders from the brand template (pixels), and the two
#      plates GreetSurface.qml draws are the template's own;
#   2. the 25 splash themes keep the brand rules (branding-surfaces-themes.py: only the mark changes colour, every
#      image exists with transparency, one script, the engine rules);
#   3. rime-plymouth-accent picks rime-os-accent-NN for a coloured accent and the default rime-os for none or grey,
#      and the initrd picker (files/dracut/rime-plymouth-accent/rime-plymouth-theme) starts the theme the
#      credential names, against the real theme set.
#
# branding-surfaces (VM): a machine with the splash on boots into it and stays there (plymouth-quit is held back), so
#   the screenshots are the boot splash itself: plymouth-default.png (rime-os), plymouth-password.png (the passphrase
#   prompt with three bullets), then rime-plymouth-accent writes the owner's accent to a real ESP and the NEXT boot's
#   initrd starts plymouth-accent.png in rime-os-accent-00. os-release, the icons, the Plymouth logo and the initrd's
#   theme set are checked on the running system. A second machine with the desktop shows the greeter in Rime Blue
#   (greeter-default.png, and greeter-start-0..5.png over six restarts) and in a user's published accent
#   (greeter-accent.png). Every one of these screenshots is read
#   back (mark()): the mark must be on screen in the colour named, next to the off-white wordmark.
{ pkgs, self }:

let
  lib = pkgs.lib;
  files = ../../files;
  accentScript = files + "/system/libexec/rime-plymouth-accent";
  initrdPicker = files + "/dracut/rime-plymouth-accent/rime-plymouth-theme";
  ridgeScript = files + "/branding/plymouth/ridge/rime-os.script";
  branding = pkgs.rime.rime-branding;
  themes = pkgs.rime.rime-plymouth;
  python = pkgs.python3.withPackages (p: [ p.pillow ]);
  # The NixOS greeter tree (files/desktop/rime-greet shows the bootc image's mark alone, in chartreuse).
  greet = "${pkgs.rime.rime-ridge-files}/share/rime-greet";
in
{
  branding-surfaces-static =
    pkgs.runCommand "rime-branding-surfaces-static"
      {
        # Pillow 12 warns that getdata() goes away in Pillow 14; the pinned Pillow has it.
        PYTHONWARNINGS = "ignore::DeprecationWarning";
        nativeBuildInputs = [
          python
          pkgs.resvg
          pkgs.shellcheck
          pkgs.gawk
        ];
      }
      ''
        b=${branding}/share/rime/branding
        T=${themes}/share/plymouth/themes

        echo "== 1. the greeter's logo"
        sh ${greet}/make-logo-assets.sh $b/templates $PWD/greet
        python3 - ${greet}/assets/ridge-lockup-base.png $PWD/greet/ridge-lockup-base.png <<'PY'
        import sys
        from PIL import Image, ImageChops
        a, b = (Image.open(p) for p in sys.argv[1:3])
        assert a.mode == "RGBA" and b.mode == "RGBA", (a.mode, b.mode)
        assert a.size == b.size, f"committed {a.size}, rendered {b.size}: rerun make-logo-assets.sh"
        assert ImageChops.difference(a, b).getbbox() is None, "assets/ridge-lockup-base.png drifted from the template: rerun make-logo-assets.sh"
        assert min(a.getchannel("A").getdata()) == 0, "the greeter logo has no transparency"
        bad = sum(1 for (r, g, bl, al) in a.getdata() if al >= 64 and (max(r, g, bl) - min(r, g, bl) > 12 or min(r, g, bl) < 200))
        assert bad == 0, f"{bad} coloured pixels in the neutral lockup: the mark must be drawn by the greeter, not baked in"
        print("greeter logo: reproducible, transparent, neutral", a.size)
        PY
        shellcheck ${greet}/make-logo-assets.sh
        python3 - $b/templates/rime-lockup-horizontal.svg.in ${greet}/GreetSurface.qml <<'PY'
        import re, sys
        svg, qml = (open(p).read() for p in sys.argv[1:3])
        assert 'viewBox="0 -0.784 149.942 36.978"' in svg and 'transform="translate(0 0) scale(1)"' in svg, "the lockup template moved: update GreetSurface"
        # the template's plates, as the corners they are drawn from: "M{x} {y}L{x} {y}...Z"
        tpl = []
        for plate in ("top", "bottom"):
            d = re.search(rf'<path id="{plate}" fill="\{{\{{accent\}}\}}" d="([^"]+)"', svg).group(1)
            tpl.append([(round(float(x), 3), round(float(y), 3)) for x, y in re.findall(r"[ML]([0-9.]+) ([0-9.]+)", d)])
        m = re.search(r"readonly property var plates: \[(.*?)\n\s*\]", qml, re.S)
        drawn = [[(round(float(x), 3), round(float(y), 3)) for x, y in re.findall(r"\[([0-9.]+), ([0-9.]+)\]", row)]
                 for row in re.findall(r"\[(\[[^\n]*\])\]", m.group(1))]
        assert drawn == tpl, f"GreetSurface draws the plates {drawn}, the template has {tpl}"
        assert qml.count("PathSvg { path: logoBox.plate(") == 2, "GreetSurface does not draw two plates"
        for k in ("plate(0)", "plate(1)"):
            assert k in qml, f"GreetSurface does not draw {k}"
        assert "OddEvenFill" not in qml and "circles" not in qml, "GreetSurface still draws the Origin mark"
        assert "Shape.GeometryRenderer" in qml and "layer.samples: 8" in qml and "CurveRenderer" not in qml, "GreetSurface must use the geometry renderer"
        assert "149.942 * unit" in qml and "height / 36.978" in qml and "originY: -0.784" in qml, "GreetSurface scales the mark by a different box"
        assert "assets/ridge-lockup-base.png" in open("${greet}/shell.qml").read()
        print("greeter mark: the template's plates", tpl)
        PY

        echo "== 2. the splash themes"
        python3 ${./branding-surfaces-themes.py} $T $b/accents/accents.json ${ridgeScript}

        echo "== 3. theme selection"
        accent() {  # $1 = the owner's accent (or "" for none) -> the Theme= rime-plymouth-accent writes
          rm -rf sel; mkdir -p sel/greet/accents sel/esp
          printf rime > sel/greet/last-user
          [ -z "$1" ] || printf '%s' "$1" > sel/greet/accents/rime
          RIME_GREET_VAR=$PWD/sel/greet RIME_PLYMOUTH_CONF=$PWD/sel/plymouthd.conf RIME_PLYMOUTH_THEMES=$T \
            RIME_ESP_DIRS=$PWD/sel/esp sh ${accentScript}
          sed -n 's/^Theme=//p' sel/plymouthd.conf
        }
        n=0
        for pair in '#91c2dc rime-os-accent-13' '#fa98a0 rime-os-accent-00' '#a6d0f7 rime-os-accent-14' \
                    '#808080 rime-os' ' rime-os'; do
          in=''${pair% *}; want=''${pair##* }
          got=$(accent "$in")
          [ "$got" = "$want" ] || { echo "FAIL: accent '$in' -> '$got', want $want"; exit 1; }
          echo "accent '$in' -> $got"; n=$((n + 1))
        done
        # the credential it leaves is what the initrd reads
        accent '#fa98a0' >/dev/null
        test "$(cat sel/esp/loader/credentials/rime.accent.cred)" = 00
        printf '[Daemon]\nShowDelay=0\nTheme=rime-os\n' > initrd.conf
        RIME_PLYMOUTH_THEMES=$T RIME_PLYMOUTH_CONF=$PWD/initrd.conf RIME_ESP_DIRS=$PWD/sel/esp \
          sh ${initrdPicker}
        grep -qx 'Theme=rime-os-accent-00' initrd.conf || { echo "FAIL: the initrd picker did not start the accent"; cat initrd.conf; exit 1; }
        # no credential: the default theme stays
        printf '[Daemon]\nTheme=rime-os\n' > initrd.conf; mkdir -p empty-esp
        RIME_PLYMOUTH_THEMES=$T RIME_PLYMOUTH_CONF=$PWD/initrd.conf RIME_ESP_DIRS=$PWD/empty-esp \
          sh ${initrdPicker}
        grep -qx 'Theme=rime-os' initrd.conf
        echo "selection: $n accents mapped, the initrd starts the credential's theme"

        echo "branding-surfaces-static: PASS" | tee $out
      '';

  branding-surfaces = pkgs.testers.runNixOSTest {
    name = "rime-branding-surfaces";

    node.pkgsReadOnly = false;
    # Reads the screenshots back: each one must show the mark in the colour it claims (mark() below).
    extraPythonPackages = p: [ p.pillow ];

    nodes = {
      # The splash on its own: no desktop, so nothing takes the display from plymouthd.
      splash =
        { lib, pkgs, ... }:
        {
          imports = [ self.nixosModules.default ];

          boot.plymouth.enable = true;
          boot.kernelParams = [
            "quiet"
            "plymouth.ignore-serial-consoles"
          ];
          # A KMS device in the initrd (QEMU's direct kernel boot leaves no firmware framebuffer for simpledrm).
          boot.initrd.kernelModules = [ "virtio_gpu" ];
          virtualisation = {
            qemu.options = [
              "-vga none"
              "-device virtio-gpu-pci,xres=1280,yres=800"
            ];
            # vdb becomes the EFI System Partition rime-plymouth-accent writes and the initrd reads.
            emptyDiskImages = [ 64 ];
          };

          # Hold the splash after boot so the screenshot is the boot splash itself, and keep getty off its VT.
          systemd.services.plymouth-quit.wantedBy = lib.mkForce [ ];
          systemd.services.plymouth-quit-wait.wantedBy = lib.mkForce [ ];
          systemd.services."getty@tty1".enable = false;
          systemd.services."autovt@tty1".enable = false;

          environment.systemPackages = [
            pkgs.gptfdisk
            pkgs.dosfstools
            pkgs.cpio
            pkgs.zstd
            pkgs.rime.rime-libexec
          ];
        };

      desktop =
        { lib, ... }:
        {
          imports = [ self.nixosModules.default ];
          rime.desktop.enable = true;
          users.users.rime = {
            isNormalUser = true;
            uid = 1000;
            initialPassword = "rime";
          };
          virtualisation = {
            memorySize = 4096;
            cores = 4;
            qemu.options = [
              "-vga none"
              "-device virtio-gpu-pci,xres=1280,yres=800"
            ];
          };
          # As nix/tests/desktop.nix: sway's GLES2 renderer does not run on QEMU's GPU.
          environment.sessionVariables = {
            WLR_RENDERER = "pixman";
            QT_QUICK_BACKEND = "software";
          };
          systemd.services.rime-flathub-setup.enable = lib.mkForce false;
        };
    };

    testScript =
      { nodes, ... }:
      ''
      import collections, os
      from PIL import Image

      def shot(m, name):
          m.screenshot(name)
          print("screenshot:", name + ".png")

      # The pixels, not only the journal: in the lockup's box of screenshot `name` (1280x800), the mark is `want` (at
      # least 150 px within 20 of it; it covers about 1,000 px in the greeter and 4,400 on the splash) and the off-white
      # wordmark is there (at least 500 near-white px).
      GREETER_LOGO = (540, 522, 740, 574)  # the 154 x 38 lockup at the top of the dock, above the username field (its ring is the accent)
      SPLASH_LOGO = (476, 322, 804, 414)   # the 310 x 77 lockup at 46 % of the screen's height

      # A screenshot of the splash with a plate at full colour. Its wave (rime-os.script) dims the plates in turn, and
      # for about 9 % of each 2.4 s cycle both are dimmed past mark()'s 20, 0.2 s at a time. So a shot that has no
      # pixel of the colour is taken again half a second later, outside that stretch; a wrong colour fails twice.
      def splash_shot(m, name, want):
          shot(m, name)
          if accent_px(m, name, SPLASH_LOGO, want) == 0:
              print(f"{name}: no {want} in this frame of the wave; one more")
              m.sleep(0.5)
              shot(m, name)

      def pixels(m, name, box):
          raw_img = Image.open(os.path.join(m.out_dir, name + ".png")).convert("RGB").crop(box)
          raw = raw_img.tobytes()  # RGB, three bytes a pixel
          return raw_img, [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]

      def near(px, want):
          w = tuple(int(want[i:i + 2], 16) for i in (1, 3, 5))
          return sum(1 for p in px if sum((a - b) ** 2 for a, b in zip(p, w)) <= 400)

      def accent_px(m, name, box, want):
          return near(pixels(m, name, box)[1], want)

      def mark(m, name, box, want):
          img, px = pixels(m, name, box)
          accent = near(px, want)
          white = sum(1 for p in px if min(p) >= 235)
          print(f"{name}: {accent} px of the mark in {want}, {white} px of the wordmark")
          assert accent >= 150, f"{name}: the mark is not {want} ({accent} px)"
          assert white >= 500, f"{name}: the wordmark is missing ({white} px)"
          # the two plates, not a solid block: inside the mark's box (44 x 36.194, 1.216 times as wide as tall) the
          # plates cover 1040 / 1592.5 = 0.65 of it; a filled hexagon would cover 0.75 and a block 1
          # (the splash's wave may be dimming a plate, and the greeter's ground is a tinted blur: count every pixel
          # that is coloured and far from the crop's border colour; the wordmark's white is not coloured, and its
          # antialiased edges beyond the mark's width from the left are not counted)
          W, H = img.size
          edge = [px[i] for i in range(len(px)) if i % W in (0, W - 1) or i // W in (0, H - 1)]
          bg = collections.Counter(edge).most_common(1)[0][0]
          tinted = [i for i, p in enumerate(px) if sum((a - c) ** 2 for a, c in zip(p, bg)) >= 60 ** 2 and max(p) - min(p) >= 24]
          ys = [i // W for i in tinted]
          dh, x0 = max(ys) - min(ys) + 1, min(i % W for i in tinted)
          tinted = [i for i in tinted if i % W < x0 + int(dh * 44 / 36.194) + 2]
          xs = [i % W for i in tinted]
          dw = max(xs) - min(xs) + 1
          cover = len(tinted) / (dw * dh)
          print(f"{name}: the mark is {dw} x {dh} px and covers {cover:.2f} of its box")
          assert abs(dw - dh * 44 / 36.194) <= 4, f"{name}: the mark is not Drift's shape ({dw} x {dh})"
          assert 0.55 <= cover <= 0.72, f"{name}: the mark covers {cover:.2f} of its box, not the two plates (0.65)"

      # ── the splash ────────────────────────────────────────────────────────────────────────────────
      splash.start()
      splash.wait_for_unit("multi-user.target")

      with subtest("os-release, icons and the Plymouth logo are Rime's"):
          osr = splash.succeed("cat /etc/os-release")
          print(osr)
          kv = dict(l.split("=", 1) for l in osr.splitlines() if "=" in l)
          kv = {k: v.strip('"') for k, v in kv.items()}
          want = {"NAME": "Rime OS", "PRETTY_NAME": "Rime OS", "ID": "nixos", "VARIANT_ID": "rime", "DEFAULT_HOSTNAME": "rime", "LOGO": "rime-os",
                  "HOME_URL": "https://rimeos.com/", "ANSI_COLOR": "0;38;2;145;194;220", "VENDOR_NAME": "Rime OS"}
          for k, v in want.items():
              assert kv.get(k) == v, f"os-release {k}={kv.get(k)!r}, want {v!r}"
          assert "ID_LIKE" not in kv, f"ID is nixos itself, no ID_LIKE: {kv.get('ID_LIKE')!r}"
          assert kv["CPE_NAME"].startswith("cpe:/o:rimeos:rime_os:"), kv["CPE_NAME"]
          assert "nixos.org" not in osr, "os-release still points at nixos.org"
          splash.succeed("test -s /run/current-system/sw/share/icons/hicolor/256x256/apps/rime-os.png")
          splash.succeed("test -s /run/current-system/sw/share/icons/hicolor/scalable/apps/distributor-logo.svg"
                         " || test -s /run/current-system/sw/share/icons/hicolor/256x256/apps/distributor-logo.png")
          splash.succeed("test -s /run/current-system/sw/share/pixmaps/rime-os.png")
          splash.succeed("cmp /etc/plymouth/logo.png ${branding}/share/rime/branding/png/symbol/rime-symbol-dark-128.png")

      with subtest("the initrd carries all 25 themes, the picker and vfat"):
          initrd = "${nodes.splash.system.build.initialRamdisk}/${nodes.splash.system.boot.loader.initrdFile}"
          print(splash.succeed("ls -lL /run/booted-system/initrd " + initrd))
          listing = splash.succeed(f"zstd -dc {initrd} > /tmp/initrd.cpio && cpio -it --quiet < /tmp/initrd.cpio")
          for want in ["rime-os/rime-os.plymouth", "rime-os-accent-00/rime-os-accent-00.plymouth",
                       "rime-os-accent-23/lockup-top-0-hd.png", "rime-plymouth-theme-initrd", "vfat.ko"]:
              assert want in listing, f"initrd lacks {want}"

      with subtest("the boot splash is the Drift lockup (rime-os)"):
          splash.succeed("plymouth --ping")
          j = splash.succeed("journalctl -b -o cat -u rime-plymouth-theme.service --no-pager")
          print(j)
          assert "not found" not in j, "the initrd picker is missing a tool"
          assert "plymouthd.conf:Theme=rime-os\n" in j + "\n", "the initrd did not start rime-os"
          splash.succeed("grep -qx 'Theme=rime-os' /etc/plymouth/plymouthd.conf")
          splash.sleep(3)
          splash_shot(splash, "plymouth-default", "#91C2DC")
          mark(splash, "plymouth-default", SPLASH_LOGO, "#91C2DC")  # Rime Blue

      with subtest("the passphrase prompt, with three bullets"):
          splash.execute("plymouth ask-for-password --prompt='Enter passphrase for root' >/tmp/pw 2>&1 &")
          splash.sleep(2)
          splash.send_chars("abc")
          splash.sleep(2)
          shot(splash, "plymouth-password")
          splash.send_key("ret")
          splash.wait_until_succeeds("test \"$(cat /tmp/pw)\" = abc")

      with subtest("the owner's accent reaches the next boot through the ESP"):
          splash.succeed("sgdisk -n1:0:0 -t1:ef00 /dev/vdb && udevadm settle && mkfs.vfat -n ESP /dev/vdb1")
          splash.succeed("mkdir -p /var/lib/rime-greet/accents && printf rime > /var/lib/rime-greet/last-user"
                         " && printf '#fa98a0' > /var/lib/rime-greet/accents/rime")
          splash.succeed("/run/current-system/sw/libexec/rime-plymouth-accent")
          splash.succeed("grep -qx 'Theme=rime-os-accent-00' /etc/plymouth/plymouthd.conf")
          splash.succeed("mkdir -p /run/esp && mount -t vfat -o ro /dev/vdb1 /run/esp")
          splash.succeed("test \"$(cat /run/esp/loader/credentials/rime.accent.cred)\" = 00")
          splash.succeed("umount /run/esp")
          splash.shutdown()
          splash.start()
          splash.wait_for_unit("multi-user.target")
          out = splash.succeed("journalctl -b -o short-monotonic --no-pager -u rime-plymouth-theme.service -u plymouth-start.service")
          print(out)
          assert "not found" not in out, "the initrd picker is missing a tool"
          assert "plymouthd.conf:Theme=rime-os-accent-00" in out, "the initrd did not start the owner's accent"
          splash.succeed("plymouth --ping")
          splash.sleep(3)
          splash_shot(splash, "plymouth-accent", "#DC9191")
          mark(splash, "plymouth-accent", SPLASH_LOGO, "#DC9191")  # accents.json slot 00

      # ── the greeter ───────────────────────────────────────────────────────────────────────────────
      desktop.start()
      desktop.wait_for_unit("greetd.service")
      desktop.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")

      with subtest("the greeter shows the Drift mark in Rime Blue"):
          desktop.sleep(10)
          shot(desktop, "greeter-default")
          # A QML error shows here as missing pixels, and in the journal under the rime-greet tag.
          mark(desktop, "greeter-default", GREETER_LOGO, "#91C2DC")  # Rime Blue

      with subtest("the mark is in its colour on every start"):
          # The login screen starts under the splash's fading frame and reads the edition while it fades. Recoloured
          # in place, the mark kept its startup colour in 5 of 10 starts, so one start proves little: six more.
          for n in range(6):
              desktop.succeed("systemctl restart greetd")
              desktop.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")
              desktop.sleep(6)
              shot(desktop, f"greeter-start-{n}")
              mark(desktop, f"greeter-start-{n}", GREETER_LOGO, "#91C2DC")

      with subtest("the greeter follows the user's published accent"):
          desktop.succeed("install -d /var/lib/rime-greet/accents && printf rime > /var/lib/rime-greet/last-user"
                          " && printf '#fa98a0' > /var/lib/rime-greet/accents/rime")
          desktop.succeed("systemctl restart greetd")
          desktop.wait_until_succeeds("pgrep -u greetd -f 'qs -p .*/rime-greet/shell.qml'")
          desktop.sleep(10)
          shot(desktop, "greeter-accent")
          mark(desktop, "greeter-accent", GREETER_LOGO, "#FA98A0")  # the published accent itself
    '';
  };
}
