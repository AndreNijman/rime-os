# checks.seamless-boot, checks.seamless-boot-luks and checks.seamless-boot-luks-root: power-on to the login screen is
# one picture.
#
# Both boot through UEFI firmware (OVMF loads the kernel itself, so the kernel gets the firmware's framebuffer and
# simpledrm drives it) with the GPU driver outside the initrd (bochs, the std VGA's driver, loads in the real root, as
# amdgpu does on a laptop: checks.kernel-boot-budget keeps every GPU driver out of the shipped initrd).
#
# seamless-boot   The screen is sampled from QEMU (screendump, as fast as the monitor answers) from power-on until the
#                 login screen is up, and every sample is put on the guest's own clock. Each is classed by its pixels:
#                 splash (black, the Origin mark in the lockup's box at 46 % of the height, nothing else lit), black
#                 (black, no mark), text (black ground with lit pixels outside the lockup's box: a text console),
#                 greeter (a lit ground: the login screen's wallpaper or gradient). Asserted:
#                   - the splash is drawn in the initrd, on the firmware framebuffer, within 3 s of plymouthd starting
#                     (a splash sample before switch-root);
#                   - from the first splash sample to the greeter there is no text sample, and no black one before the
#                     greeter's compositor (sway) starts: the mark stays on the screen across the GPU driver's takeover
#                     and greetd's start. sway's own first frame is black until its background client draws the
#                     splash's frame; that black is allowed (under 2 s, printed) and must end in the splash's frame;
#                   - VT 1's text buffer holds nothing the greeter printed, and the kernel's framebuffer console never
#                     took VT 1 over during the boot (no "fbcon: Taking over console": nothing printed on the console);
#                   - plymouthd let go of the display from greetd's PAM session and quit keeping its last frame
#                     (--retain-splash) after the greeter said it had drawn (rime-plymouth-handover's kernel log lines),
#                     which it says only once it has put a frame out: the shipped greeter, started again under a
#                     headless sway, writes no marker with no output and writes it with one.
#                   - once plymouthd has quit keeping its frame, the kernel's console framebuffer (/dev/fb0, its fbdev
#                     emulation) holds nothing. The kernel shows that buffer whenever a compositor exits and none
#                     holds the display (a logout, a greeter restart), and plymouthd draws its splash into it on a boot
#                     where /dev/fb0's udev event reaches it before it has the GPU's card open: then the boot splash
#                     came back between two login screens. rime-test-console-frame puts something there on every
#                     boot, so this does not depend on that race.
#                 Then, with the splash's picture made unreadable (its links pointed at nothing, as a link left by
#                 another generation would be), greetd is restarted: between the old login screen and the new one the
#                 screen is black (what the console framebuffer holds), and the login screen starts as it did before
#                 the splash was carried over, black from the compositor and then the login screen at full
#                 brightness, with no splash and no fade in between. One kind of sample is let through there, at most
#                 two of them and only at an edge of the gap: one whose every lit pixel is lit the same in the login
#                 screen on that side of the gap (a QEMU read while bochs was copying a frame into the buffer it
#                 displays, or a first frame with only part of the login screen in it). The test proves the rule on
#                 two made-up frames: half the settled login screen on black passes, a band of console pixels does
#                 not.
# seamless-boot-luks  An encrypted volume the initrd must open. The passphrase prompt is on the screen within 3 s of
#                 plymouthd starting (on simpledrm: no GPU driver in the initrd), and the passphrase typed at it opens
#                 the volume. Before UseSimpledrm, plymouthd ignored simpledrm for its DeviceTimeout (8 s) and the
#                 prompt was not drawn until then.
# seamless-boot-luks-root  The root itself is the encrypted volume, opened as a passphrase-only machine opens it
#                 (rime.luks: rd.luks.uuid= on the command line, no crypttab entry) and mounted by its label, as
#                 rime.rootfs mounts it. Plymouth asks (plymouthd answers --ping, systemd-ask-password-plymouth is active,
#                 the console agent is not, a request is pending) and the prompt is on the splash; it is still there
#                 110 s after power-on, past the initrd's 90 s device timeout; a wrong passphrase typed on the VM's
#                 keyboard is refused and asked again; the right one opens the root and the login screen comes up.
#
# Mutants (nix build path:.#checks.x86_64-linux.seamless-boot.mutants.<name>; each must FAIL):
#   no-simpledrm   UseSimpledrm removed: no splash in the initrd                          (seamless-boot, and -luks)
#   no-handover    plymouth quits before greetd, as plymouth ships it                     (seamless-boot)
#   no-retain      plymouth quits after the greeter drew, without --retain-splash         (seamless-boot)
#   no-splash-bg   the greeter starts without the splash's frame (black, no mark)         (seamless-boot)
#   loud           kernel messages on the console (loglevel 7 instead of `quiet`)         (seamless-boot)
#   early-drawn    the greeter says it has drawn when its client has loaded, frame or not (seamless-boot)
#   ungated-overlay  the login screen covers itself with black and fades in although the splash's picture did not
#                  load                                                                   (seamless-boot)
#   keeps-console-frame  the handover leaves the console framebuffer as plymouthd left it (seamless-boot)
#   agent-outside-initrd  plymouth built against pkgs.systemd: no agent answers the prompt (seamless-boot-luks, -luks-root)
#   root-wait-unordered  the root's device job not ordered after cryptsetup.target (nix/modules/luks.nix): the initrd
#                  gives up on the root 90 s after it starts, with the prompt still up                (seamless-boot-luks-root)
{ pkgs, self }:

let
  inherit (pkgs) lib;

  ovmf = "${pkgs.OVMF.fd}/FV/OVMF.fd";
  pw = "rime-lab-passphrase";
  # The root's device unit, as the initrd names /dev/disk/by-label/rime-root (rime.rootfs's label).
  rootDeviceUnit = "dev-disk-by\\x2dlabel-rime\\x2droot.device";

  # The passphrase prompt on the splash, read from the screen (both LUKS checks).
  promptOnScreen = ''
    def prompt_on_screen():
        machine.screenshot("luks-now")
        rgb = Image.open(os.path.join(machine.out_dir, "luks-now.png")).convert("RGB")
        w, h = rgb.size
        # the splash's mark in Rime Blue (#91C2DC) in the lockup's box, not the firmware's logo: Rime Blue's
        # proportions (r:g:b = 0.66:0.88:1) at any brightness, since the prompt dims the mark
        box = rgb.crop((w // 2 - int(h * 0.22), int(h * 0.39), w // 2 + int(h * 0.22), int(h * 0.53)))
        raw = box.tobytes()
        blue = sum(1 for i in range(0, len(raw), 3)
                   if raw[i + 2] > 60 and 0.55 < raw[i] / raw[i + 2] < 0.78 and 0.78 < raw[i + 1] / raw[i + 2] < 0.98)
        # the prompt sits under the lockup (which ends at about 51 % of the height): lit pixels from 54 % to 66 %
        band = rgb.convert("L").crop((w // 4, int(h * 0.54), 3 * w // 4, int(h * 0.66))).point(lambda v: 255 if v > 120 else 0)
        return blue > 300 and band.histogram()[255] > 150
  '';

  mutantModules = {
    no-simpledrm = { lib, ... }: { boot.plymouth.extraConfig = lib.mkForce ""; };
    no-handover = { lib, pkgs, config, ... }: {
      services.greetd.greeterManagesPlymouth = lib.mkForce false;
      systemd.services.plymouth-quit.after = lib.mkForce [ ];
      systemd.services.plymouth-quit.serviceConfig.ExecStart = lib.mkForce [ "" "-${config.boot.plymouth.package}/bin/plymouth quit" ];
      security.pam.services.greetd.rules.session.rime-plymouth-handover.enable = lib.mkForce false;
    };
    no-retain = { lib, pkgs, config, ... }: {
      systemd.services.plymouth-quit.serviceConfig.ExecStart = lib.mkForce [ "" (pkgs.writeShellScript "rime-test-quit" ''
        f=/run/user/$(${pkgs.coreutils}/bin/id -u greetd)/rime-greet-drawn
        for _ in $(${pkgs.coreutils}/bin/seq 200); do [ -e "$f" ] && break; ${pkgs.coreutils}/bin/sleep 0.1; done
        exec ${config.boot.plymouth.package}/bin/plymouth quit
      '') ];
    };
    no-splash-bg = { pkgs, ... }: {
      systemd.services.rime-test-no-splash-frame = {
        after = [ "rime-greet-publish.service" ];
        before = [ "greetd.service" ];
        wantedBy = [ "greetd.service" ];
        serviceConfig.Type = "oneshot";
        script = "rm -f /var/lib/rime-greet/wallpapers/.splash.png /var/lib/rime-greet/wallpapers/.splash-hd.png";
      };
    };
    loud = { lib, ... }: { boot.consoleLogLevel = lib.mkForce 7; };
    # the greeter says it has drawn as soon as its client has loaded, before any frame of it is out
    early-drawn = { lib, ... }: {
      nixpkgs.overlays = lib.mkAfter [
        (_: prev: {
          rime = prev.rime // {
            rime-ridge-files = prev.runCommand "rime-ridge-files-early-drawn" { } ''
              cp -r ${prev.rime.rime-ridge-files} $out; chmod -R u+w $out
              substituteInPlace $out/share/rime-greet/shell.qml \
                --replace-fail 'property bool drawn: false' 'property bool drawn: true
    Component.onCompleted: drawnProc.running = true'
            '';
          };
        })
      ];
    };
    # the carried-over splash shown whether or not its picture loaded (as first written): black, then a fade
    ungated-overlay = { lib, ... }: {
      nixpkgs.overlays = lib.mkAfter [
        (_: prev: {
          rime = prev.rime // {
            rime-ridge-files = prev.runCommand "rime-ridge-files-ungated" { } ''
              cp -r ${prev.rime.rime-ridge-files} $out; chmod -R u+w $out
              substituteInPlace $out/share/rime-greet/shell.qml \
                --replace-fail 'visible: splashFrame.status === Image.Ready && opacity > 0' 'visible: opacity > 0'
            '';
          };
        })
      ];
    };
    # the handover without its last step: what the console framebuffer holds stays there
    keeps-console-frame = { lib, ... }: {
      nixpkgs.overlays = lib.mkAfter [
        (_: prev: {
          rime = prev.rime // {
            rime-libexec = prev.runCommand "rime-libexec-keeps-console-frame" { } ''
              cp -r ${prev.rime.rime-libexec} $out; chmod -R u+w $out
              substituteInPlace $out/libexec/rime-plymouth-handover \
                --replace-fail '                clear_console_framebuffers' '                :'
            '';
          };
        })
      ];
    };
    # plymouth built against pkgs.systemd again (as before the fix): its password agent unit names a binary the
    # initrd does not carry.
    agent-outside-initrd = { lib, pkgs, ... }: {
      boot.plymouth.package = lib.mkForce pkgs.plymouth;
    };
    root-wait-unordered = { lib, ... }: {
      boot.initrd.systemd.units.${rootDeviceUnit}.text = lib.mkForce "[Unit]\n";
    };
  };

  common = { lib, pkgs, ... }: {
    imports = [ self.nixosModules.default ];
    rime.desktop.enable = true;
    # As on every shipped machine (rime.rootfs turns it on): an unencrypted boot carries rime.luks's initrd units too.
    rime.luks.enable = true;
    virtualisation = {
      memorySize = 4096;
      cores = 4;
      # OVMF boots the kernel QEMU hands it (-kernel), as a firmware boots a loader's kernel: through the EFI stub,
      # with the firmware's framebuffer (GOP) described to the kernel, which simpledrm then drives. std VGA: the
      # firmware's display and, once bochs loads in the real root, the kernel's own driver for the same panel.
      qemu.options = [ "-bios ${ovmf}" "-vga none" "-device VGA,xres=1280,yres=800,edid=on" ];
    };
    # The real root loads the GPU driver, never the initrd (the shipped initrd has none: checks.kernel-boot-budget);
    # the test asserts that bochs came up after switch-root.
    boot.kernelModules = [ "bochs" ];
    # As in checks.desktop: the greeter host renders with pixman on QEMU's display.
    environment.sessionVariables = {
      WLR_RENDERER = "pixman";
      QT_QUICK_BACKEND = "software";
    };
    systemd.services.rime-flathub-setup.enable = lib.mkForce false;
    # What plymouthd leaves in the kernel's console framebuffer on a boot where it opened /dev/fb0 (its frame-buffer
    # renderer, beside its DRM one: ply-device-manager.c takes the fb device when its udev event arrives before plymouthd
    # has the card open). Traced here with a kprobe on fb_open: plymouthd opened and mapped /dev/fb0 0.25 s after bochs
    # registered on a boot that then showed the splash between two login screens, and did not open it on three boots
    # that showed black there. Written on every boot, before greetd, so the checks do not depend on that race: a white
    # band across 10-20 % of the height (the sampler's "text").
    systemd.services.rime-test-console-frame = {
      wantedBy = [ "greetd.service" ];
      before = [ "greetd.service" ];
      serviceConfig = { Type = "oneshot"; RemainAfterExit = true; };
      path = [ pkgs.coreutils ];
      script = ''
        f=/sys/class/graphics/fb0
        for _ in $(seq 100); do [ "$(cat $f/name 2>/dev/null)" = bochs-drmdrmfb ] && break; sleep 0.1; done
        [ "$(cat $f/name)" = bochs-drmdrmfb ]
        stride=$(cat $f/stride); rows=$(cut -d, -f2 $f/virtual_size)
        head -c $(( stride * (rows / 10) )) /dev/zero | tr '\0' '\377' \
          | dd of=/dev/fb0 bs="$stride" seek=$(( rows / 10 )) conv=notrunc status=none
        echo "wrote $(( rows / 10 )) rows into the console framebuffer"
      '';
    };
    # What happened around the handover, on the guest's clock (the test prints it next to the screen samples).
    environment.systemPackages = [
      (pkgs.writeShellScriptBin "rime-test-handover-events" ''
        journalctl -b -o short-monotonic --no-pager \
          | grep -E 'Switching root|Initialized (bochs|simpledrm)|Started greetd|class .greeter.|Terminate Plymouth|rime-plymouth-handover|Taking over console' \
          | cut -c1-150
        tck=$(getconf CLK_TCK)
        for c in sway .swaybg-wrapped .quickshell-wra; do
          for p in $(pgrep -x "$c"); do echo "$c started $(awk -v t="$tck" '{printf "%.2f", $22/t}' /proc/"$p"/stat)"; done
        done
      '')
    ];
    # The test VM's kernel also writes to a serial console (ttyS0), which plymouthd would otherwise drive in text
    # mode instead of the splash (as in checks.branding-surfaces); a laptop has none.
    # No plymouth.debug: with the test framework's console=tty0 plymouthd writes its trace on VT 1, which makes the
    # framebuffer console take the screen; the handover's own log lines say what plymouthd was asked.
    boot.kernelParams = [ "plymouth.ignore-serial-consoles" ];
    # The shipped console log level (desktop.nix: 3, with `quiet`); the test framework raises it to 7 for its own
    # serial log, which would print the whole kernel log on the screen the test watches.
    boot.consoleLogLevel = lib.mkOverride 60 3;
  };

  mk = mutant: pkgs.testers.runNixOSTest {
    name = "rime-seamless-boot" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;
    globalTimeout = 2400;
    passthru.mutants = lib.optionalAttrs (mutant == null) (lib.mapAttrs (name: _: mk name) mutantModules);
    extraPythonPackages = p: [ p.pillow ];

    nodes.machine = { lib, ... }: {
      imports = [ common ] ++ lib.optional (mutant != null) mutantModules.${mutant};
    };

    testScript = ''
      import os, threading, time
      from PIL import Image, ImageChops, ImageStat

      frames = []          # (wall time, class, detail)
      keep = {}            # class -> first image of that class after the splash, kept as evidence
      # while hold is set: the last login-screen image before the first sample that is not one, the first five
      # after it, and up to ten others that are not black, by sample index
      held_before = []     # (at most one image)
      held_after = []
      held_odd = {}
      hold = threading.Event()
      in_gap = threading.Event()
      stop = threading.Event()
      shots = os.path.join(machine.out_dir, "frames")
      os.makedirs(shots, exist_ok=True)

      def classify(img):
          w, h = img.size
          img = img.convert("RGB")
          # the lockup's box: the splash draws it centred, its middle at 46 % of the height, 112/1200 of it tall
          bw, bh = int(h * 0.22), int(h * 0.07)
          box = (w // 2 - bw, int(h * 0.46) - bh, w // 2 + bw, int(h * 0.46) + bh)
          corners = [img.crop((x, y, x + 40, y + 40)) for x, y in ((0, 0), (w - 40, 0), (0, h - 40), (w - 40, h - 40))]
          ground = max(max(ImageStat.Stat(c).mean) for c in corners)
          lit = img.convert("L").point(lambda v: 255 if v > 40 else 0)
          lit_all = lit.histogram()[255]
          lit_box = lit.crop(box).histogram()[255]
          r, g, b = img.crop(box).split()
          blue = ImageChops.multiply(ImageChops.subtract(b, r).point(lambda v: 255 if v > 20 else 0),
                                     b.point(lambda v: 255 if v > 60 else 0)).histogram()[255]
          outside = lit_all - lit_box
          if ground > 3:
              cls = "greeter"
          elif outside > 40:
              cls = "text"
          elif blue > 200:
              cls = "splash"
          else:
              cls = "black"
          return cls, f"ground={ground:.0f} outside={outside} mark={blue}"

      def sample():
          while not stop.is_set():
              p = os.path.join(shots, "cur.ppm")
              t = time.monotonic()
              try:
                  machine.send_monitor_command(f"screendump {p}")
                  img = Image.open(p)
                  img.load()
              except Exception:
                  time.sleep(0.05)
                  continue
              cls, det = classify(img)
              # every change of class is kept as evidence (the first sample of each run)
              if (not frames or frames[-1][1] != cls) and len(keep) < 80:
                  keep[len(frames)] = cls
                  img.convert("RGB").save(os.path.join(shots, f"{len(frames):04d}-{cls}.png"))
              if hold.is_set():
                  if cls == "greeter" and not in_gap.is_set():
                      held_before[:] = [img.convert("RGB")]
                  elif cls == "greeter" and len(held_after) < 5:
                      held_after.append(img.convert("RGB"))
                  elif cls != "greeter" and cls != "black" and len(held_odd) < 10:
                      held_odd[len(frames)] = img.convert("RGB")
                  if cls != "greeter":
                      in_gap.set()
              frames.append((t, cls, det))

      machine.start()
      th = threading.Thread(target=sample, daemon=True)
      th.start()
      machine.wait_for_unit("greetd.service", timeout=600)
      machine.wait_until_succeeds("test -e /run/user/$(id -u greetd)/rime-greet-drawn", timeout=300)
      machine.wait_until_fails("pgrep -x plymouthd", timeout=120)
      time.sleep(4)
      stop.set(); th.join()

      # Put every sample on the guest's clock (CLOCK_MONOTONIC from kernel start).
      t0 = time.monotonic(); up = float(machine.succeed("cut -d' ' -f1 /proc/uptime")); t1 = time.monotonic()
      off = (t0 + t1) / 2 - up
      g = [(t - off, c, d) for t, c, d in frames]

      def journal_time(pattern, unit_opts=""):
          # (no match is an answer, None: the pipeline's status is sed's)
          _, out = machine.execute(f"journalctl -b -o short-monotonic --no-pager {unit_opts} | grep -m1 -E {pattern!r} | sed -E 's/^\\[ *([0-9.]+)\\].*/\\1/'")
          return float(out.strip()) if out.strip() else None

      # the events around the handover, on the same clock
      print(machine.succeed("rime-test-handover-events"))
      t_root = journal_time("Switching root")
      t_greetd = journal_time("Started greetd.service")
      # the marker's mtime on the guest's monotonic clock: all three read in the guest, in one command
      m, now, up = map(float, machine.succeed("echo $(stat -c %.9Y /run/user/$(id -u greetd)/rime-greet-drawn) $(date +%s.%N) $(cut -d' ' -f1 /proc/uptime)").split())
      t_drawn = m - (now - up)
      print(f"{len(g)} samples; switch-root {t_root}, greetd {t_greetd}, greeter drawn {t_drawn:.2f}")
      last = None
      for t, c, d in g:
          if c != last:
              print(f"  {t:7.2f}  {c:8s} {d}")
              last = c

      with subtest("the splash is drawn in the initrd, on the firmware framebuffer"):
          first_splash = next((t for t, c, _ in g if c == "splash"), None)
          assert first_splash is not None, "the splash never showed"
          assert t_root is not None and first_splash < t_root, f"first splash at {first_splash}, switch-root at {t_root}"
          # within 3 s of plymouthd, not after its 8 s DeviceTimeout (the mark is a few pixels in its first 0.4 s)
          t_ply = journal_time("Starting Show Plymouth")
          print(f"plymouthd started {t_ply}, first splash sample {first_splash:.2f}")
          assert t_ply is not None, "no plymouthd start in the journal"
          assert first_splash - t_ply < 3.0, f"the splash took {first_splash - t_ply:.1f} s to show"
          machine.succeed("journalctl -b -k --no-pager | grep -q 'Initialized simpledrm'")
          # the GPU driver arrived in the real root, after the splash was up
          t_bochs = journal_time("Initialized bochs", "-k")
          assert t_bochs is not None and t_bochs > t_root, f"bochs at {t_bochs}, switch-root at {t_root}"

      with subtest("from the splash to the greeter: no text console; the mark leaves only while the compositor starts"):
          # The one gap left: sway's own first frame (its output enable, before any client has drawn) is black until
          # its background client draws the splash's frame. Black is allowed from the compositor's start and must end
          # in that frame, never in the greeter or text; before the compositor starts the splash may not leave at all.
          t_sway = float(machine.succeed("awk -v t=$(getconf CLK_TCK) '{printf \"%.2f\", $22/t}' /proc/$(pgrep -u greetd -x sway)/stat"))
          first_greeter = next((t for t, c, _ in g if c == "greeter" and t > t_greetd), None)
          assert first_greeter is not None, "the greeter never showed"
          between = [(t, c, d) for t, c, d in g if first_splash <= t < first_greeter]
          print(f"{len(between)} samples from the first splash to the greeter ({first_greeter - first_splash:.1f} s); compositor started {t_sway:.2f}")
          assert len(between) >= 20, f"only {len(between)} samples: too few to say"
          # QEMU's std VGA cannot hand its firmware mode to bochs as a laptop's GPU does (amdgpu's seamless boot,
          # i915's fastboot): when plymouthd's first frame on bochs sets the mode, QEMU shows one garbage frame.
          # That moment, within 3 s of bochs registering, may hold up to 0.3 s of anything; it is printed.
          glitch = [x for x in between if x[1] != "splash" and t_bochs <= x[0] <= t_bochs + 3.0 and x[0] < t_sway]
          if glitch:
              print(f"GPU driver takeover (VM only): {len(glitch)} samples from {glitch[0][0]:.2f} to {glitch[-1][0]:.2f}: {glitch[0][1]} {glitch[0][2]}")
              assert glitch[-1][0] - glitch[0][0] <= 0.3, "the GPU driver's takeover left the splash for more than 0.3 s"
          between = [x for x in between if x not in glitch]
          text = [x for x in between if x[1] not in ("splash", "black")]
          assert not text, "text or another screen between the splash and the greeter: " + "; ".join(f"{t:.2f} {c} {d}" for t, c, d in text[:8])
          early = [x for x in between if x[1] == "black" and x[0] < t_sway]
          assert not early, "the splash left before the compositor started: " + "; ".join(f"{t:.2f} {c}" for t, c, _ in early[:8])
          black = [t for t, c, _ in between if c == "black"]
          if black:
              print(f"black from {black[0]:.2f} to {black[-1]:.2f} ({black[-1] - black[0]:.2f} s, {len(black)} samples)")
              assert black[-1] - black[0] < 2.0, "the compositor's black lasted 2 s or more"
          assert between[-1][1] == "splash", f"the last sample before the greeter is {between[-1][1]}, not the splash's frame"

      with subtest("the greeter says it has drawn only once it has put a frame out"):
          # The shipped greeter, started again by the same build's sway, headless, in a runtime directory of its own:
          # with no output it can put no frame out, so it must not write the marker (that would let plymouthd quit
          # keeping its frame for a login screen nobody can see); with one output it must. The two runs differ only
          # in the output count, and the first is only evidence if the greeter really loaded in it.
          sway_pid = machine.succeed("pgrep -u greetd -x sway").split()[0]
          sway = machine.succeed(f"readlink /proc/{sway_pid}/exe").strip()
          conf = machine.succeed(f"tr '\\0' '\\n' < /proc/{sway_pid}/cmdline | grep -A1 -xE -- '-c|--config' | tail -1").strip()
          launch = machine.succeed(f"grep -o '/nix/store/[^ ]*/bin/qs -p [^;]*' {conf}").strip()
          print(f"greeter: {launch}")
          machine.succeed("install -d -m 700 -o greetd -g greetd /tmp/drawn-probe")
          machine.succeed(f"printf 'exec \"%s > /tmp/drawn-probe/qs.log 2>&1\"\\n' '{launch}' > /tmp/drawn-probe/sway.conf")
          def probe(outputs, wait):
              machine.succeed("rm -f /tmp/drawn-probe/rime-greet-drawn /tmp/drawn-probe/qs.log")
              machine.execute(
                  "runuser -u greetd -- env -i PATH=/run/current-system/sw/bin HOME=/tmp/drawn-probe"
                  " XDG_RUNTIME_DIR=/tmp/drawn-probe WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1"
                  f" WLR_HEADLESS_OUTPUTS={outputs} WLR_RENDERER=pixman QT_QUICK_BACKEND=software"
                  f" timeout {wait} {sway} -c /tmp/drawn-probe/sway.conf >/dev/null 2>&1")
              loaded = machine.execute("grep -q 'Configuration Loaded' /tmp/drawn-probe/qs.log")[0] == 0
              drawn = machine.execute("test -e /tmp/drawn-probe/rime-greet-drawn")[0] == 0
              print(f"{outputs} output(s), {wait} s: greeter loaded {loaded}, marker {drawn}")
              return loaded, drawn
          loaded, drawn = probe(0, 20)
          assert loaded, "the greeter did not load without an output: its silence proves nothing"
          assert not drawn, "the greeter said it had drawn with no output to draw on"
          loaded, drawn = probe(1, 20)
          assert loaded and drawn, f"with an output the greeter did not say it had drawn (loaded {loaded})"

      with subtest("VT 1 never showed text: nothing printed on it, the framebuffer console never took it over"):
          # (plymouth.debug traces onto VT 1 in this VM, whose kernel has console=tty0; a laptop's VT 1 is empty)
          vt = machine.succeed("cat /dev/vcs1 | tr -s ' '")
          for sign in ("rime-greet-session", "[wlr]", "Launching config", "quickshell", "Found config"):
              assert sign not in vt, f"the greeter printed on VT 1 ({sign!r}): {vt[:300]!r}"
          # with `quiet` and the console log level at 3 nothing writes to it, so it is never taken over at all
          t_fbcon = journal_time("fbcon: Taking over console", "-k")
          print(f"fbcon took the console over at {t_fbcon} (None: never)")
          assert t_fbcon is None, f"the framebuffer console took VT 1 over at {t_fbcon}"

      with subtest("plymouthd quit keeping its last frame, once the greeter had drawn"):
          hl = machine.succeed("journalctl -b -k --no-pager | grep rime-plymouth-handover || true")
          print(hl)
          assert "the splash let go of the display for the login screen" in hl, "plymouthd was never deactivated"
          assert "the splash ended, keeping its last frame" in hl, "plymouthd did not quit with --retain-splash"
          machine.succeed("test \"$(cat /sys/class/tty/tty0/active)\" = tty1")

      with subtest("the kernel's console framebuffer holds nothing of the splash once it has ended"):
          # rime-test-console-frame put a band there before greetd started (as plymouthd draws its splash there on
          # some boots); the handover cleared it after plymouthd quit
          machine.succeed("journalctl -b -u rime-test-console-frame --no-pager | grep -q 'rows into the console framebuffer'")
          lit = int(machine.succeed("tr -d '\\000' < /dev/fb0 | wc -c").strip())
          print(f"/dev/fb0: {lit} bytes not zero")
          assert lit == 0, f"the console framebuffer still holds {lit} bytes that are not black"

      with subtest("between two login screens the screen is black; without a picture that loads, no splash, no fade"):
          machine.succeed("ln -sfn /nonexistent/rime-splash.png /var/lib/rime-greet/wallpapers/.splash.png")
          machine.succeed("ln -sfn /nonexistent/rime-splash.png /var/lib/rime-greet/wallpapers/.splash-hd.png")
          frames.clear(); keep.clear(); stop.clear()
          held_before.clear(); held_after.clear(); held_odd.clear(); in_gap.clear(); hold.set()
          shots = os.path.join(machine.out_dir, "frames-no-picture")
          os.makedirs(shots, exist_ok=True)
          th = threading.Thread(target=sample, daemon=True)
          th.start()
          machine.succeed("systemctl restart greetd.service")
          machine.wait_until_succeeds("test -e /run/user/$(id -u greetd)/rime-greet-drawn", timeout=120)
          time.sleep(5)
          stop.set(); th.join(); hold.clear()
          # the login screen as it stays, read once it has been up for 5 s
          machine.send_monitor_command(f"screendump {os.path.join(shots, 'settled.ppm')}")
          settled = Image.open(os.path.join(shots, "settled.ppm")).convert("RGB")
          # on the guest's clock, as above
          t_sway2 = float(machine.succeed("awk -v t=$(getconf CLK_TCK) '{printf \"%.2f\", $22/t}' /proc/$(pgrep -n -u greetd -x sway)/stat"))
          every = [(t - off, c, float(d.split()[0].split("=")[1])) for t, c, d in frames]
          last = None
          for t, c, gr in every:
              if (c, round(gr)) != last:
                  print(f"  {t:7.2f}  {c:8s} ground={gr:.0f}")
                  last = (c, round(gr))
          print(f"new compositor started {t_sway2:.2f}")
          # Nothing of the boot splash at any point: not while the display is between compositors (the kernel then shows
          # its console framebuffer, which the handover cleared), not from the new login screen.
          splash = [x for x in every if x[1] == "splash"]
          assert not splash, f"a splash frame after the splash ended: {splash[:3]}"
          # From the old login screen's last frame to the new one's first: black, and nothing lit (the console
          # framebuffer, then the new compositor's own first frame).
          gone = next((i for i, x in enumerate(every) if x[1] != "greeter"), None)
          assert gone is not None, "the old login screen never left the screen"
          back = next((i for i in range(gone, len(every)) if every[i][1] == "greeter"), None)
          assert back is not None, "no login screen after the restart"
          between = every[gone:back]
          print(f"between the login screens: {len(between)} samples, {every[gone][0]:.2f} to {every[back][0]:.2f} "
                f"(the first after: {frames[back][2]})")
          # One exception. bochs copies each new frame into the one buffer QEMU displays, in place, and QEMU's
          # screendump can read it halfway through the copy: part old frame, part new (seen locally: a black top over
          # the login screen's lower part, 148,520 pixels lit, 384 of them unlike the login screen). A sample at the
          # edge of the gap whose every lit pixel is lit the same in the login screen on that side is let through:
          # the first two samples, against the old login screen; the last two, once the new compositor runs, against
          # the new one; at most two of them. That covers such a read, and equally a first frame the new login screen
          # draws with only part of itself in it. Text on the console, a splash, or anything else drawn there is not.
          def stray(img, refs):
              mask = img.convert("L").point(lambda v: 255 if v > 40 else 0)
              n = mask.histogram()[255]
              off = min((ImageChops.multiply(ImageChops.difference(img, r).convert("L").point(lambda v: 255 if v > 24 else 0),
                                             mask).histogram()[255] for r in refs), default=n)
              return n, off, mask.getbbox()
          def torn(n, off):
              return n > 0 and off <= n // 100
          lit, tolerated = [], []
          for i in range(gone, back):
              t, c, gr = every[i]
              if c == "black":
                  continue
              img = held_odd.get(i)
              if img is None:
                  lit.append(f"{t:.2f} {c} {frames[i][2]} (the first ten are kept)")
                  continue
              img.save(os.path.join(shots, f"gap-{i:04d}-{c}.png"))
              if i <= gone + 1:
                  refs, side = held_before, "the old login screen"
              elif i >= back - 2 and t >= t_sway2:
                  refs, side = held_after + [settled], "the new login screen"
              else:
                  refs, side = [], "nothing (not at an edge of the gap)"
              n, off, bbox = stray(img, refs)
              note = f"{t:.2f} {c} {frames[i][2]}: {n} pixels lit in {bbox}, {off} of them not lit so in {side}"
              print("  " + note)
              if torn(n, off) and len(tolerated) < 2:
                  tolerated.append(note)
              else:
                  lit.append(note)
          assert not lit, "between the login screens: " + "; ".join(lit[:8])
          if tolerated:
              print(f"{len(tolerated)} sample(s) at an edge of the gap with only the login screen's pixels lit, let through")
          # and the exception holds: half the settled login screen on black passes, the fixture's band on black does
          # not. (Not the first image after the gap: on CI that was a dim frame, ground=27, nothing lit in its lower
          # part.)
          ref = settled
          w, h = ref.size
          half = Image.new("RGB", (w, h))
          half.paste(ref.crop((0, h * 6 // 10, w, h)), (0, h * 6 // 10))
          band = Image.new("RGB", (w, h))
          band.paste((255, 255, 255), (0, h // 10, w, h // 5))
          assert stray(half, [ref])[0] > 10000, f"the login screen's lower part has too little lit to test with: {stray(half, [ref])}"
          assert torn(*stray(half, [ref])[:2]), f"a torn read of the login screen is not let through: {stray(half, [ref])}"
          assert not torn(*stray(band, [ref])[:2]), f"a band of console pixels is let through: {stray(band, [ref])}"
          # judged from the new compositor's start: before it, the old greeter is still up or the display is between
          # compositors (above)
          seq = [x for x in every if x[0] >= t_sway2]
          print(f"{len(seq)} samples from the new compositor's start")
          assert len(seq) >= 20, f"only {len(seq)} samples"
          final = seq[-1][2]
          assert seq[-1][1] == "greeter" and final > 10, f"the login screen is not up at the end: {seq[-1]}"
          # once the login screen's ground is lit it is at its own brightness: a fade from black puts samples between
          ramp = [x for x in seq if 0.15 * final < x[2] < 0.85 * final]
          print(f"final ground {final:.0f}; {len(ramp)} part-way")
          assert len(ramp) <= 1, "the login screen faded in: " + "; ".join(f"{t:.2f} ground={gr:.0f}" for t, _, gr in ramp[:8])
    '';
  };

  mkLuks = mutant: pkgs.testers.runNixOSTest {
    name = "rime-seamless-boot-luks" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;
    globalTimeout = 1800;
    passthru.mutants = lib.optionalAttrs (mutant == null) {
      no-simpledrm = mkLuks "no-simpledrm";
      agent-outside-initrd = mkLuks "agent-outside-initrd";
    };
    extraPythonPackages = p: [ p.pillow ];

    nodes.machine = { lib, pkgs, ... }: {
      imports = [ common ] ++ lib.optional (mutant != null) mutantModules.${mutant};
      # A LUKS2 volume made at build time; the initrd asks for its passphrase through plymouth.
      virtualisation.qemu.drives = [{
        name = "crypt";
        file = "/tmp/rime-crypt.img";
        driveExtraOpts = { format = "raw"; };
        # named, since the list's order decides which of vda/vdb it is
        deviceExtraOpts = { serial = "rimecrypt"; };
      }];
      # mkOverride 9: the test VM's module empties boot.initrd.luks.devices with mkVMOverride (10).
      boot.initrd.luks.devices = lib.mkOverride 9 {
        cryptdata = {
          device = "/dev/disk/by-id/virtio-rimecrypt";
          crypttabExtraOpts = [ "tries=0" ];
        };
      };
      # Not a root device, so nothing would wait for it: the initrd must open it before switching root, as it must
      # an encrypted root.
      boot.initrd.systemd.targets.initrd = {
        wants = [ "systemd-cryptsetup@cryptdata.service" ];
        after = [ "systemd-cryptsetup@cryptdata.service" ];
      };
      testing.initrdBackdoor = true;
    };

    testScript = ''
      import os, subprocess, time
      from PIL import Image

      # The volume's disk; the first boot finds no LUKS header on it (the initrd's unit fails, nothing waits on it), and
      # the volume is made from the running system. The second boot is the one measured.
      subprocess.run(["${pkgs.coreutils}/bin/truncate", "-s", "32M", "/tmp/rime-crypt.img"], check=True)
      machine.start()
      machine.switch_root()
      machine.wait_for_unit("multi-user.target", timeout=900)
      machine.succeed("echo -n ${pw} | ${pkgs.cryptsetup}/bin/cryptsetup luksFormat --type luks2 -q --pbkdf pbkdf2 --iter-time 1 /dev/disk/by-id/virtio-rimecrypt -")
      machine.shutdown()
      machine.start()

      ${promptOnScreen}

      t_seen = None
      for _ in range(600):
          if prompt_on_screen():
              t_seen = time.monotonic()
              break
          time.sleep(0.1)
      assert t_seen is not None, "the passphrase prompt never showed"
      machine.screenshot("luks-prompt")
      # put the moment it was seen on the guest's clock, and compare with plymouthd's start (initrd backdoor)
      t0 = time.monotonic(); up = float(machine.succeed("cut -d' ' -f1 /proc/uptime")); t1 = time.monotonic()
      seen = up - ((t0 + t1) / 2 - t_seen)
      # plymouthd's start, from its own /proc entry (field 22, in clock ticks: 100 a second on x86_64); the initrd has
      # no grep or sed, so the journal is read here
      pid = machine.succeed("cat /run/plymouth/pid").strip()
      started = int(machine.succeed(f"cat /proc/{pid}/stat").rsplit(")", 1)[1].split()[19]) / 100
      jl = machine.succeed("journalctl -b -k -o short-monotonic --no-pager").splitlines()
      print(f"plymouthd started {started:.2f} s, the prompt was on screen by {seen:.2f} s")
      with subtest("the passphrase prompt is drawn on the firmware framebuffer within 3 s of plymouthd"):
          assert seen - started < 3.0, f"the prompt took {seen - started:.1f} s to show"
          assert any("Initialized simpledrm" in x for x in jl), "simpledrm did not drive the firmware framebuffer"
          assert not any("Initialized bochs" in x for x in jl), "a GPU driver was loaded in the initrd"
      with subtest("the passphrase typed at it opens the volume"):
          machine.send_chars("${pw}\n")
          machine.switch_root()
          machine.wait_for_unit("multi-user.target", timeout=600)
          machine.succeed("test -b /dev/mapper/cryptdata")
    '';
  };

  luksUuid = "0d0d0d0d-7b4e-4a51-8d1c-d1d1d1d1d1d1";
  # The shipped configuration orders its root's device after cryptsetup.target as this check's machine does.
  shippedRootWait = (self.nixosConfigurations.rime.config.boot.initrd.systemd.units.${rootDeviceUnit} or { text = ""; }).text;
  mkLuksRoot = mutant: assert lib.hasInfix "After=cryptsetup.target" shippedRootWait; pkgs.testers.runNixOSTest {
    name = "rime-seamless-boot-luks-root" + lib.optionalString (mutant != null) "-mutant-${mutant}";
    node.pkgsReadOnly = false;
    globalTimeout = 1800;
    passthru.mutants = lib.optionalAttrs (mutant == null) {
      agent-outside-initrd = mkLuksRoot "agent-outside-initrd";
      root-wait-unordered = mkLuksRoot "root-wait-unordered";
    };
    extraPythonPackages = p: [ p.pillow ];

    nodes.machine = { lib, ... }: {
      imports = [ common ] ++ lib.optional (mutant != null) mutantModules.${mutant};
      # The root as a passphrase-only machine has it: opened from rd.luks.uuid= alone (rime.luks; on a real machine
      # host.toml puts it on the command line), no crypttab entry, so systemd-cryptsetup's own retry count; mounted by
      # its filesystem label (rime.rootfs mounts /dev/disk/by-label/rime-root), whose device unit has the initrd's
      # default timeout.
      rime.luks = {
        enable = true;
        uuid = luksUuid;
      };
      virtualisation.qemu.drives = [{
        name = "root";
        file = "/tmp/rime-root.luks";
        driveExtraOpts = { format = "raw"; };
        deviceExtraOpts = { serial = "rimeroot"; };
      }];
      virtualisation.rootDevice = "/dev/disk/by-label/rime-root";
      # The test harness gives every device 300 s; a shipped initrd sets none, so systemd's 90 s applies.
      boot.initrd.systemd.settings.Manager.DefaultDeviceTimeoutSec = lib.mkForce 90;
      testing.initrdBackdoor = true;
    };

    testScript = ''
      import os, subprocess, time
      from PIL import Image

      # The volume, made on the host without privileges: an ext4 labelled rime-root, encrypted by qemu-img, the LUKS
      # UUID set by cryptsetup (a header write). qemu-img writes LUKS1 (cryptsetup cannot convert its header to LUKS2);
      # the initrd's path (generator, systemd-cryptsetup, the password agents) is the same for both versions.
      def run(*argv):
          subprocess.run(list(argv), check=True)
      run("${pkgs.coreutils}/bin/truncate", "-s", "512M", "/tmp/rime-root.raw")
      run("${pkgs.e2fsprogs}/bin/mkfs.ext4", "-q", "-L", "rime-root", "/tmp/rime-root.raw")
      run("${pkgs.qemu_kvm}/bin/qemu-img", "convert", "--object", "secret,id=pw,data=${pw}", "-f", "raw", "-O", "luks",
          "-o", "key-secret=pw,iter-time=10", "/tmp/rime-root.raw", "/tmp/rime-root.luks")
      os.unlink("/tmp/rime-root.raw")
      run("${pkgs.cryptsetup}/bin/cryptsetup", "--disable-locks", "-q", "luksUUID", "--uuid", "${luksUuid}", "/tmp/rime-root.luks")

      machine.start()

      ${promptOnScreen}

      def wait_prompt(what):
          for _ in range(600):
              if prompt_on_screen():
                  return
              time.sleep(0.1)
          machine.screenshot("luks-root-no-prompt")
          raise AssertionError(f"{what}: the passphrase prompt is not on the splash")

      def asked_by_plymouth():
          """The pending request is plymouth's to answer: its agent runs, the console's stands down for plymouthd."""
          machine.succeed("plymouth --ping")
          machine.wait_until_succeeds("systemctl is-active systemd-ask-password-plymouth.service", timeout=30)
          console = machine.execute("systemctl is-active systemd-ask-password-console.service")[1].strip()
          assert console != "active", f"the console agent is {console}"
          asks = machine.succeed("echo /run/systemd/ask-password/ask.*").strip()
          assert "*" not in asks, "no pending password request"
          return asks

      def cryptsetup_log():
          return machine.succeed("journalctl -b -o cat --no-pager SYSLOG_IDENTIFIER=systemd-cryptsetup")

      wait_prompt("first boot")
      machine.screenshot("luks-root-prompt")
      with subtest("plymouth asks for the passphrase"):
          print("pending:", asked_by_plymouth())

      with subtest("the prompt waits for the user past the initrd's device timeout"):
          # a device job times out 90 s after it starts running; the root's label appears only once the volume is open
          while float(machine.succeed("cut -d' ' -f1 /proc/uptime")) < 110:
              time.sleep(2)
          emergency = machine.execute("systemctl is-active emergency.target")[1].strip()
          assert emergency != "active", "the initrd gave up waiting for the root"
          wait_prompt("after 110 s")
          asked_by_plymouth()

      with subtest("a wrong passphrase typed on the keyboard is refused and asked again"):
          machine.send_chars("not-${pw}\n")
          for _ in range(150):
              if "incorrect" in cryptsetup_log().lower():
                  break
              time.sleep(0.2)
          print(cryptsetup_log())
          assert "incorrect" in cryptsetup_log().lower(), "systemd-cryptsetup did not refuse the wrong passphrase"
          machine.fail("test -e /dev/mapper/luks-${luksUuid}")
          wait_prompt("after a wrong passphrase")
          asked_by_plymouth()
          machine.screenshot("luks-root-asked-again")

      with subtest("the right passphrase typed on the keyboard opens the root and the login screen comes up"):
          machine.send_chars("${pw}\n")
          machine.switch_root()
          machine.wait_for_unit("greetd.service", timeout=600)
          machine.wait_until_succeeds("test -e /run/user/$(id -u greetd)/rime-greet-drawn", timeout=300)
          machine.screenshot("luks-root-greeter")
          src = machine.succeed("findmnt -no SOURCE /").strip()
          assert src == "/dev/mapper/luks-${luksUuid}", src
          agent = machine.succeed("journalctl -b -o cat --no-pager -u systemd-ask-password-plymouth.service")
          assert "203/EXEC" not in agent, agent
          cycles = machine.succeed("journalctl -b -o cat --no-pager | grep -i 'ordering cycle' || true").strip()
          assert not cycles, cycles
    '';
  };
in
{
  seamless-boot = mk null;
  seamless-boot-luks = mkLuks null;
  seamless-boot-luks-root = mkLuksRoot null;
}
