# Stand-ins for the kernel modules rime-sound loads: a sound card with the Pixel 7a's names, PCMs and controls that plays
# into nothing. The PCMs are the kernel's own dummy card.
{ stdenv, kernel }:

stdenv.mkDerivation {
  name = "rime-fake-sound-${kernel.version}";
  src = ./.;
  nativeBuildInputs = kernel.moduleBuildDependencies;
  hardeningDisable = [ "pic" ];
  postPatch = ''
    tar xf ${kernel.src} --wildcards --strip-components=3 '*/sound/drivers/dummy.c'
    mv dummy.c snd-soc-cs35l41-spi.c
    mv cs35l41.c snd-soc-cs35l41.c
    substituteInPlace snd-soc-cs35l41-spi.c \
      --replace-fail '"Dummy PCM", device,' 'device == 5 ? "EP6 playback" : device == 8 ? "EP1 capture" : "Other", device,' \
      --replace-fail 'if (substream->pcm->device & 1)' 'if (0)' \
      --replace-fail '#define MAX_PCM_DEVICES		4' '#define MAX_PCM_DEVICES 9' \
      --replace-fail '[0 ... (SNDRV_CARDS - 1)] = 1};' '[0 ... (SNDRV_CARDS - 1)] = 9};' \
      --replace-fail 'static int dummy_pcm_trigger(' $'#include "controls.h"\nstatic int dummy_pcm_trigger(' \
      --replace-fail 'return get_dummy_ops(substream)->start(substream);' 'fake_dsp(substream, true); return get_dummy_ops(substream)->start(substream);' \
      --replace-fail 'return get_dummy_ops(substream)->stop(substream);' 'fake_dsp(substream, false); return get_dummy_ops(substream)->stop(substream);' \
      --replace-fail 'ops = &dummy_systimer_ops;' 'if (!fake_route(substream)) return -EINVAL; ops = &dummy_systimer_ops;' \
      --replace-fail 'err = snd_card_dummy_new_mixer(dummy);' 'err = fake_add_controls(card);' \
      --replace-fail 'strscpy(card->driver, "Dummy")' 'strscpy(card->driver, "aoc-snd-card")' \
      --replace-fail 'strscpy(card->shortname, "Dummy")' 'strscpy(card->shortname, "google,aoc-snd-card")' \
      --replace-fail 'sprintf(card->longname, "Dummy %i", dev + 1)' 'strscpy(card->longname, "google,aoc-snd-card")' \
      --replace-fail '#define SND_DUMMY_DRIVER	"snd_dummy"' '#define SND_DUMMY_DRIVER "sound-aoc"' \
      --replace-fail ' i, NULL, 0);' ' PLATFORM_DEVID_NONE, NULL, 0);'
    echo 'obj-m := fake-aoc.o snd-soc-cs35l41.o snd-soc-cs35l41-spi.o' > Makefile
    echo 'ccflags-y := -Wno-unused-function' >> Makefile
  '';
  makeFlags = kernel.commonMakeFlags ++ [
    "-C ${kernel.dev}/lib/modules/${kernel.modDirVersion}/build"
    "INSTALL_MOD_PATH=${placeholder "out"}"
    # updates comes before the kernel's own modules of the same name.
    "INSTALL_MOD_DIR=updates"
  ];
  preBuild = ''makeFlagsArray+=("M=$PWD")'';
  buildFlags = [ "modules" ];
  installTargets = [ "modules_install" ];
}
