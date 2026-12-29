# mobile-sound: the phone's sound from its start to PipeWire, on a made-up sound card with the Pixel 7a's names.
#
# rime-sound, ALSA's profile and PipeWire are the real ones. The card has the 7a's PCMs and controls and plays into
# nothing (./fake-sound), so this shows that the parts fit together, not that anything can be heard.
{ pkgs }:

pkgs.testers.runNixOSTest {
  name = "rime-mobile-sound";
  requiredFeatures.kvm = false;

  nodes.machine = { config, lib, pkgs, ... }: {
    imports = [ ../sound ];
    boot.extraModulePackages = [ (pkgs.callPackage ./fake-sound { inherit (config.boot.kernelPackages) kernel; }) ];
    boot.kernelModules = [ "fake-aoc" ];
    # The overlay's node, and the amplifiers' firmware from the owner's factory image.
    systemd.services.rime-sound.unitConfig.ConditionPathExists = lib.mkForce "/sys/bus/platform/devices/181d0000.aoc";
    systemd.tmpfiles.rules = map (file: "f /lib/firmware/updates/cirrus/cs35l41-dsp1-spk-prot-lynx${file} 0644 root root - x") [
      ".wmfw" "-top.bin" "-bottom.bin"
    ];
    # Both speakers' records: resistance, status, checksum, ambient temperature, two unused.
    environment.etc."speaker.cal".source = pkgs.runCommand "speaker.cal" { nativeBuildInputs = [ pkgs.python3 ]; } ''
      python3 -c 'import struct, sys; sys.stdout.buffer.write(struct.pack("<12I", 5000, 1, 5001, 25, 0, 0, 6000, 1, 6001, 25, 0, 0))' > $out
    '';
    virtualisation.emptyDiskImages = [ 64 ]; # its one partition becomes persist
    users.users.alice = {
      isNormalUser = true;
      uid = 1000;
      linger = true;
      extraGroups = [ "audio" ]; # on the phone, the seat gives this
    };
    security.rtkit.enable = true;
    services.pipewire = {
      enable = true;
      alsa.enable = true;
      pulse.enable = true;
    };
    environment.systemPackages = with pkgs; [ alsa-utils e2fsprogs jq pulseaudio util-linux ];
  };

  testScript = ''
    import json

    def value(name):
        return machine.succeed(f"amixer -c 0 cget name='{name}' | sed -n 's/^  : values=//p'").strip()

    def digital():
        return [value(f"{amp} Digital PCM Volume") for amp in ("Top", "Bottom")]

    def alice(command):
        return f"su -l alice -c 'export XDG_RUNTIME_DIR=/run/user/1000; {command}'"

    def ports(kind):
        found = json.loads(machine.succeed(alice(f"pactl -f json list {kind}")))
        return {port["name"]: node["name"] for node in found for port in node["ports"]}

    def heard_again():
        machine.wait_until_succeeds("rime-sound status | grep 'speakers on: quiet'", timeout=60)
        machine.wait_until_succeeds(alice("pactl list sinks short | grep alsa_output"), timeout=60)
        machine.succeed(alice("paplay /tmp/tone.wav & sleep 2; grep RUNNING /proc/asound/card0/pcm5p/sub0/status; wait"))

    machine.wait_for_unit("multi-user.target")

    with subtest("without calibration the card works and the speakers stay muted"):
        machine.wait_for_unit("rime-sound.service")
        assert digital() == ["0", "0"], digital()
        assert "speakers off" in machine.succeed("rime-sound status")
        assert machine.succeed("cat /sys/module/snd_soc_cs35l41/parameters/boost_en").strip() == "N"
        machine.succeed("rime-sound speakers quiet")
        print(machine.succeed("rime-sound status"))
        assert "muted: this phone has no persist partition" in machine.succeed("rime-sound status")
        assert digital() == ["0", "0"], digital()

    with subtest("PipeWire has a speaker and a microphone"):
        machine.wait_until_succeeds(alice("pactl list sinks short | grep -v auto_null"), timeout=120)
        assert "[Out] Speaker" in ports("sinks"), ports("sinks")
        assert "[In] Mic" in ports("sources"), ports("sources")
        assert value("BUILDIN MIC ID CAPTURE LIST") == "0,2,-1,-1"
        assert value("TDM_0_RX Format") == "3"

    with subtest("recording and playing at once"):
        machine.succeed("rime-sound tone /tmp/tone.wav --seconds 4")
        machine.succeed(alice("timeout 8 parecord --channels=1 /tmp/record.wav & sleep 2; paplay /tmp/tone.wav; wait") + " >&2")
        assert int(machine.succeed("stat -c %s /tmp/record.wav")) > 200000

    with subtest("with the factory's calibration the speakers come on, quietly"):
        machine.succeed(
            "echo 'name=persist' | sfdisk --label gpt /dev/vdb", "udevadm settle", "mke2fs -q -t ext4 /dev/vdb1",
            "debugfs -w -R 'mkdir audio' /dev/vdb1", "debugfs -w -R 'write /etc/speaker.cal audio/speaker.cal' /dev/vdb1",
            "systemctl restart rime-sound",
        )
        status = machine.succeed("rime-sound status")
        assert "speakers on: quiet" in status, status
        assert status.count("protection 2/0/0, calibration 2, 30.0 C") == 2, status
        assert digital() == ["657", "657"], digital()
        assert value("Top DSP1 Protection cd CAL_R") == "0x00,0x00,0x13,0x88"
        assert "5000" not in machine.succeed("journalctl -u rime-sound")

    with subtest("the earpiece for one call, chosen by the phone's user"):
        machine.succeed(alice("rime-sound-route earpiece"))
        assert (value("Top PCM Source"), digital()) == ("0", ["657", "0"]), digital()
        machine.succeed(alice("timeout 12 parecord /tmp/call.wav & sleep 2; paplay /tmp/tone.wav & sleep 4; rime-sound-route speaker; rime-sound-route earpiece; wait"))
        assert int(machine.succeed("stat -c %s /tmp/call.wav")) > 1000000
        machine.wait_until_succeeds("rime-sound status | grep 'playing to the speaker'", timeout=30)
        assert (value("Top PCM Source"), digital()) == ("1", ["657", "657"]), digital()

    with subtest("nothing runs while nothing plays"):
        pid = machine.succeed("systemctl show -P MainPID rime-sound").strip()
        machine.wait_until_succeeds("grep -x closed /proc/asound/card0/pcm5p/sub0/status", timeout=30)
        turns = f"sleep 3; grep ctxt /proc/{pid}/status"
        before = machine.succeed(turns)
        assert machine.succeed(turns) == before, before

    with subtest("a fault while playing mutes both and keeps the microphone"):
        machine.succeed("rime-sound tone /tmp/long.wav --seconds 30")
        machine.succeed(alice("paplay /tmp/long.wav > /dev/null 2>&1 &"))
        machine.wait_until_succeeds("grep RUNNING /proc/asound/card0/pcm5p/sub0/status", timeout=30)
        machine.sleep(5)
        assert digital() == ["657", "657"], machine.succeed("rime-sound status")
        machine.succeed("amixer -c 0 cset name='Bottom DSP1 Protection cd CSPL_STATE' 0,0,0,1")
        machine.wait_until_succeeds("rime-sound status | grep 'speakers muted: Bottom CSPL_STATE is 1'", timeout=10)
        assert digital() == ["0", "0"], digital()
        machine.succeed(alice("timeout 5 parecord /tmp/after.wav || true"), "test $(stat -c %s /tmp/after.wav) -gt 100000")
        machine.succeed("amixer -c 0 cset name='Bottom DSP1 Protection cd CSPL_STATE' 0,0,0,0")

    with subtest("a start that never finished keeps the sound off until someone says so"):
        machine.succeed("touch /var/lib/rime-sound/started")
        machine.fail("systemctl restart rime-sound")
        assert digital() == ["0", "0"], digital()
        machine.succeed("rime-sound retry")
        assert digital() == ["657", "657"], digital()

    with subtest("stopping the guard mutes"):
        machine.succeed("systemctl stop rime-sound")
        assert digital() == ["0", "0"], digital()

    with subtest("PipeWire takes the card back after it went away, as in every restart on the phone"):
        machine.succeed("echo sound-aoc > /sys/bus/platform/drivers/sound-aoc/unbind")
        machine.succeed("echo sound-aoc > /sys/bus/platform/drivers/sound-aoc/bind", "udevadm settle", "sleep 5")
        # Not PipeWire's before the guard says so.
        machine.fail(alice("pactl list sinks short | grep alsa_output"))
        machine.succeed("systemctl start rime-sound")
        heard_again()
        machine.fail("journalctl -b | grep 'playback open failed'")

    with subtest("a crash of the guard mutes, and it comes back"):
        machine.succeed(alice("paplay /tmp/long.wav > /dev/null 2>&1 &"), "sleep 2", "systemctl kill -s KILL rime-sound")
        machine.wait_until_succeeds("journalctl -u rime-sound | grep 'Scheduled restart job'", timeout=30)
        heard_again()
  '';
}
