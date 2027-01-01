{ writeShellApplication, bluez, jq, systemd, gnugrep, coreutils }:

writeShellApplication {
  name = "rime-le-audio";
  runtimeInputs = [ bluez jq systemd gnugrep coreutils ];
  runtimeEnv = {
    BLUETOOTHD = "${bluez}/libexec/bluetooth/bluetoothd";
    MICROPHONES = ./microphones.jq;
  };
  text = builtins.readFile ./rime-le-audio.sh;
}
