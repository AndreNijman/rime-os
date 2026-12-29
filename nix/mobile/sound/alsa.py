"""The mixer controls of one sound card and silence for one of its PCMs, through alsa-lib."""

import ctypes
import errno
import os
import time
from ctypes import byref, c_char_p, c_int, c_long, c_ubyte, c_uint, c_ulong, c_void_p

BOOLEAN, INTEGER, ENUMERATED, BYTES = 1, 2, 3, 4
MIXER = 2

_CALLS = {
    "snd_ctl_open": (c_int, c_void_p, c_char_p, c_int),
    "snd_ctl_close": (c_int, c_void_p),
    "snd_ctl_elem_list_malloc": (c_int, c_void_p),
    "snd_ctl_elem_list_free_space": (None, c_void_p),
    "snd_ctl_elem_list_free": (None, c_void_p),
    "snd_ctl_elem_list": (c_int, c_void_p, c_void_p),
    "snd_ctl_elem_list_get_count": (c_uint, c_void_p),
    "snd_ctl_elem_list_get_used": (c_uint, c_void_p),
    "snd_ctl_elem_list_alloc_space": (c_int, c_void_p, c_uint),
    "snd_ctl_elem_list_get_name": (c_char_p, c_void_p, c_uint),
    "snd_ctl_elem_id_malloc": (c_int, c_void_p),
    "snd_ctl_elem_id_clear": (None, c_void_p),
    "snd_ctl_elem_id_set_interface": (None, c_void_p, c_int),
    "snd_ctl_elem_id_set_name": (None, c_void_p, c_char_p),
    "snd_ctl_elem_info_malloc": (c_int, c_void_p),
    "snd_ctl_elem_info_set_id": (None, c_void_p, c_void_p),
    "snd_ctl_elem_info_get_id": (None, c_void_p, c_void_p),
    "snd_ctl_elem_info": (c_int, c_void_p, c_void_p),
    "snd_ctl_elem_info_get_type": (c_int, c_void_p),
    "snd_ctl_elem_info_get_count": (c_uint, c_void_p),
    "snd_ctl_elem_info_get_max": (c_long, c_void_p),
    "snd_ctl_elem_info_get_items": (c_uint, c_void_p),
    "snd_ctl_elem_info_set_item": (None, c_void_p, c_uint),
    "snd_ctl_elem_info_get_item_name": (c_char_p, c_void_p),
    "snd_ctl_elem_value_malloc": (c_int, c_void_p),
    "snd_ctl_elem_value_set_id": (None, c_void_p, c_void_p),
    "snd_ctl_elem_read": (c_int, c_void_p, c_void_p),
    "snd_ctl_elem_write": (c_int, c_void_p, c_void_p),
    "snd_ctl_elem_value_get_boolean": (c_int, c_void_p, c_uint),
    "snd_ctl_elem_value_set_boolean": (None, c_void_p, c_uint, c_long),
    "snd_ctl_elem_value_get_integer": (c_long, c_void_p, c_uint),
    "snd_ctl_elem_value_set_integer": (None, c_void_p, c_uint, c_long),
    "snd_ctl_elem_value_get_enumerated": (c_uint, c_void_p, c_uint),
    "snd_ctl_elem_value_set_enumerated": (None, c_void_p, c_uint, c_uint),
    "snd_ctl_elem_value_get_byte": (c_ubyte, c_void_p, c_uint),
    "snd_ctl_elem_value_set_byte": (None, c_void_p, c_uint, c_ubyte),
}
_PCM_CALLS = {
    "snd_pcm_open": (c_int, c_void_p, c_char_p, c_int, c_int),
    "snd_pcm_nonblock": (c_int, c_void_p, c_int),
    "snd_pcm_set_params": (c_int, c_void_p, c_int, c_int, c_uint, c_uint, c_int, c_uint),
    "snd_pcm_writei": (c_long, c_void_p, c_void_p, c_ulong),
    "snd_pcm_recover": (c_int, c_void_p, c_int, c_int),
    "snd_pcm_drop": (c_int, c_void_p),
    "snd_pcm_close": (c_int, c_void_p),
    "snd_strerror": (c_char_p, c_int),
}
PLAYBACK, NONBLOCK, S16_LE, READ_WRITE = 0, 1, 2, 3
_KINDS = {BOOLEAN: "boolean", INTEGER: "integer", ENUMERATED: "enumerated", BYTES: "byte"}


def _library(calls):
    library = ctypes.CDLL(os.environ.get("RIME_SOUND_ALSA", "libasound.so.2"))
    for name, (result, *arguments) in calls.items():
        call = getattr(library, name)
        call.restype, call.argtypes = result, arguments
    return library


class Silence:
    """Plays zeros and nothing else, as four periods of 20 ms, which is how Google opens the speakers' PCM."""

    def __init__(self, card, pcm):
        self._lib = _library(_PCM_CALLS)
        self._pcm = c_void_p()
        self._zeros = bytes(960 * 2 * 2)
        # Whoever else has it, such as PipeWire looking at a new card, lets go of it soon.
        end = time.monotonic() + 5
        while (result := self._lib.snd_pcm_open(byref(self._pcm), f"hw:{card},{pcm}".encode(), PLAYBACK, NONBLOCK)) == -errno.EBUSY:
            if time.monotonic() > end:
                break
            time.sleep(0.1)
        self._check("open", result)
        try:
            self._check("wait", self._lib.snd_pcm_nonblock(self._pcm, 0))
            self._check("set up", self._lib.snd_pcm_set_params(self._pcm, S16_LE, READ_WRITE, 2, 48000, 0, 80000))
        except OSError:
            self._lib.snd_pcm_close(self._pcm)
            raise

    def _check(self, what, result):
        if result < 0:
            raise OSError(f"the speakers' PCM: {what}: {self._lib.snd_strerror(result).decode()}")

    def play(self):
        """20 ms more. It returns once they fit into the buffer."""
        written = self._lib.snd_pcm_writei(self._pcm, self._zeros, 960)
        if written < 0:
            self._check("play", self._lib.snd_pcm_recover(self._pcm, written, 1))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._lib.snd_pcm_drop(self._pcm)
        self._lib.snd_pcm_close(self._pcm)


class Controls:
    """Integers and switches read as a number, choices as their name, and bytes as one big-endian number, which is how
    the amplifiers' DSP firmware lays out its words. What cannot be read is None."""

    def __init__(self, card):
        self._lib = _library(_CALLS)
        self._ctl = self._new("snd_ctl_open", f"hw:{card}".encode(), 0)
        self._id = self._new("snd_ctl_elem_id_malloc")
        self._info = self._new("snd_ctl_elem_info_malloc")
        self._value = self._new("snd_ctl_elem_value_malloc")

    def _call(self, name, *arguments):
        return getattr(self._lib, f"snd_ctl_{name}")(*arguments)

    def _new(self, call, *arguments):
        pointer = c_void_p()
        if getattr(self._lib, call)(byref(pointer), *arguments) < 0:
            raise OSError(f"{call} failed")
        return pointer

    def close(self):
        if self._ctl:
            self._call("close", self._ctl)
            self._ctl = None

    def names(self):
        found = self._new("snd_ctl_elem_list_malloc")
        try:
            if self._call("elem_list", self._ctl, found) < 0:
                return []
            if self._call("elem_list_alloc_space", found, self._call("elem_list_get_count", found)) < 0:
                return []
            if self._call("elem_list", self._ctl, found) < 0:
                return []
            used = self._call("elem_list_get_used", found)
            return [self._call("elem_list_get_name", found, i).decode(errors="replace") for i in range(used)]
        finally:
            self._call("elem_list_free_space", found)
            self._call("elem_list_free", found)

    def _look_up(self, name):
        """The control's kind and size, with its id in self._id."""
        # ALSA looks by number before it looks by name, so the number the last look-up left behind has to go.
        self._call("elem_id_clear", self._id)
        self._call("elem_id_set_interface", self._id, MIXER)
        self._call("elem_id_set_name", self._id, name.encode())
        self._call("elem_info_set_id", self._info, self._id)
        if self._call("elem_info", self._ctl, self._info) < 0:
            return None, 0
        self._call("elem_info_get_id", self._info, self._id)
        self._call("elem_value_set_id", self._value, self._id)
        return self._call("elem_info_get_type", self._info), self._call("elem_info_get_count", self._info)

    def _choice(self, index):
        self._call("elem_info_set_item", self._info, index)
        if self._call("elem_info", self._ctl, self._info) < 0:
            return None
        return self._call("elem_info_get_item_name", self._info).decode()

    def maximum(self, name):
        kind, _ = self._look_up(name)
        return self._call("elem_info_get_max", self._info) if kind == INTEGER else None

    def read(self, name):
        kind, count = self._look_up(name)
        if kind not in _KINDS or self._call("elem_read", self._ctl, self._value) < 0:
            return None
        values = [self._call(f"elem_value_get_{_KINDS[kind]}", self._value, i) for i in range(count)]
        if kind == BYTES:
            return int.from_bytes(bytes(values), "big")
        return self._choice(values[0]) if kind == ENUMERATED else values[0]

    def write(self, name, value):
        """Sets every channel. Whether it was accepted."""
        kind, count = self._look_up(name)
        if kind not in _KINDS:
            return False
        if kind == ENUMERATED:
            items = [self._choice(i) for i in range(self._call("elem_info_get_items", self._info))]
            if value not in items:
                return False
            value = items.index(value)
        values = value.to_bytes(count, "big") if kind == BYTES else [value] * count
        for index, one in enumerate(values):
            self._call(f"elem_value_set_{_KINDS[kind]}", self._value, index, one)
        return self._call("elem_write", self._ctl, self._value) >= 0
