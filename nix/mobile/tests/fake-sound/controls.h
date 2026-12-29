/* The mixer controls of the Pixel 7a's sound card that Rime touches, as plain memory. Included by a copy of the kernel's
 * dummy sound card, which has the PCMs. */

static const char * const fake_source[] = { "ASP", "DSP" };
static const char * const fake_rx[] = { "None", "ASPRX1", "ASPRX2" };
static const char * const fake_firmware[] = { "Protection", "Calibration", "Diagnostic" };
static const char * const fake_channels[] = { "One", "Two", "Three", "Four" };
static const char * const fake_format[] = { "S16_LE", "S24_LE", "S24_3LE", "S32_LE" };
static const char * const fake_rate[] = { "SR_8K", "SR_48K", "SR_96K" };

struct fake_control {
	const char *name;
	snd_ctl_elem_type_t type;
	int count;
	long max;
	const char * const *items;
	long value[4];
};

#define NUMBER(n, m, ...) { n, SNDRV_CTL_ELEM_TYPE_INTEGER, 1, m, NULL, { __VA_ARGS__ } }
#define SWITCH(n) { n, SNDRV_CTL_ELEM_TYPE_BOOLEAN, 1, 1 }
#define CHOICE(n, i) { n, SNDRV_CTL_ELEM_TYPE_ENUMERATED, 1, ARRAY_SIZE(i), i }
#define WORD(n, ...) { n, SNDRV_CTL_ELEM_TYPE_BYTES, 4, 0, NULL, { __VA_ARGS__ } }
/* -20 dB as the driver starts them, which rime-sound has to take away at once. */
#define AMPLIFIER(a) \
	NUMBER(a " Digital PCM Volume", 817, 657), NUMBER(a " Analog PCM Volume", 10), \
	NUMBER(a " HW Noise Gate Enable", 63), SWITCH(a " DRE Switch"), SWITCH(a " DSP1 Preload Switch"), \
	CHOICE(a " PCM Source", fake_source), CHOICE(a " DSP1 Firmware", fake_firmware), \
	CHOICE(a " DSP RX1 Source", fake_rx), CHOICE(a " DSP RX2 Source", fake_rx), \
	WORD(a " DSP1 Protection cd CAL_R"), WORD(a " DSP1 Protection cd CAL_STATUS"), \
	WORD(a " DSP1 Protection cd CAL_CHECKSUM"), WORD(a " DSP1 Protection cd CAL_AMBIENT"), \
	WORD(a " DSP1 Protection cd CAL_SET_STATUS", 0, 0, 0, 2), WORD(a " DSP1 Protection cd HALO_STATE", 0, 0, 0, 2), \
	WORD(a " DSP1 Protection cd CSPL_STATE"), WORD(a " DSP1 Protection cd CSPL_ERRORNO"), \
	WORD(a " DSP1 Protection cd CSPL_TEMPERATURE", 0, 7, 0x80, 0), WORD(a " DSP1 Protection cd HALO_HEARTBEAT")

static struct fake_control fake_controls[] = {
	AMPLIFIER("Top"),
	AMPLIFIER("Bottom"),
	CHOICE("TDM_0_RX Chan", fake_channels), CHOICE("TDM_0_RX Format", fake_format), CHOICE("TDM_0_RX Sample Rate", fake_rate),
	CHOICE("TDM_0_TX Chan", fake_channels), CHOICE("TDM_0_TX Format", fake_format), CHOICE("TDM_0_TX Sample Rate", fake_rate),
	SWITCH("TDM_0_RX Mixer EP6"), SWITCH("EP1 TX Mixer INTERNAL_MIC_TX"), SWITCH("MIC DC Blocker"),
	NUMBER("MIC Record Soft Gain (dB)", 30),
	{ "BUILDIN MIC ID CAPTURE LIST", SNDRV_CTL_ELEM_TYPE_INTEGER, 4, 3, NULL, { -1, -1, -1, -1 } },
};

/* As on the phone, the amplifiers' DSPs start with the first sound. Until then the kernel cannot read what they say of
 * themselves, and while nothing plays they pause. */
static bool fake_started, fake_playing;

static bool fake_is_speaker(struct snd_pcm_substream *substream)
{
	return substream->stream == SNDRV_PCM_STREAM_PLAYBACK && substream->pcm->device == 5;
}

static void fake_dsp(struct snd_pcm_substream *substream, bool plays)
{
	if (!fake_is_speaker(substream))
		return;
	fake_playing = plays;
	fake_started |= plays;
}

/* The speakers' PCM does not open without its route. */
static bool fake_route(struct snd_pcm_substream *substream)
{
	int i;

	for (i = 0; fake_is_speaker(substream) && i < ARRAY_SIZE(fake_controls); i++)
		if (!strcmp(fake_controls[i].name, "TDM_0_RX Mixer EP6"))
			return fake_controls[i].value[0];
	return true;
}

static int fake_info(struct snd_kcontrol *kcontrol, struct snd_ctl_elem_info *info)
{
	struct fake_control *control = &fake_controls[kcontrol->private_value];

	if (control->items)
		return snd_ctl_enum_info(info, 1, control->max, control->items);
	info->type = control->type;
	info->count = control->count;
	if (control->type != SNDRV_CTL_ELEM_TYPE_BYTES) {
		info->value.integer.min = control->count > 1 ? -1 : 0;
		info->value.integer.max = control->max;
	}
	return 0;
}

static int fake_get(struct snd_kcontrol *kcontrol, struct snd_ctl_elem_value *value)
{
	struct fake_control *control = &fake_controls[kcontrol->private_value];
	int i;

	if (!fake_started && (strstr(control->name, "HALO_") || strstr(control->name, "CSPL_") || strstr(control->name, "_SET_")))
		return -EPERM;
	if (strstr(control->name, "HEARTBEAT") && fake_playing)
		control->value[3] = (control->value[3] + 1) & 0xff;
	for (i = 0; i < control->count; i++) {
		if (control->items)
			value->value.enumerated.item[i] = control->value[i];
		else if (control->type == SNDRV_CTL_ELEM_TYPE_BYTES)
			value->value.bytes.data[i] = control->value[i];
		else
			value->value.integer.value[i] = control->value[i];
	}
	return 0;
}

static int fake_put(struct snd_kcontrol *kcontrol, struct snd_ctl_elem_value *value)
{
	struct fake_control *control = &fake_controls[kcontrol->private_value];
	int i;

	for (i = 0; i < control->count; i++) {
		if (control->items)
			control->value[i] = value->value.enumerated.item[i];
		else if (control->type == SNDRV_CTL_ELEM_TYPE_BYTES)
			control->value[i] = value->value.bytes.data[i];
		else
			control->value[i] = value->value.integer.value[i];
	}
	return 1;
}

static int fake_add_controls(struct snd_card *card)
{
	int i, err;

	fake_started = false;
	for (i = 0; i < ARRAY_SIZE(fake_controls); i++) {
		struct snd_kcontrol_new new = {
			.iface = SNDRV_CTL_ELEM_IFACE_MIXER, .name = fake_controls[i].name,
			.info = fake_info, .get = fake_get, .put = fake_put, .private_value = i,
		};

		err = snd_ctl_add(card, snd_ctl_new1(&new, NULL));
		if (err < 0)
			return err;
	}
	return 0;
}
