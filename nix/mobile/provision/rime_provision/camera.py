"""Takes the cameras' settings out of the 7a's own camera software, with OmaMobile's extractor (MIT).

The sensors and their receiver need register settings that only Google's camera software has. It builds them with code,
so there is no file to copy: the extractor runs that code in a processor emulator and writes down the result.
"""

import os
import subprocess
import sys
from pathlib import Path

from .common import Refused

PACKAGE = "apex/com.google.pixel.camera.hal.apex"
SOFTWARE = "lib64/liblyric_hwl.so"
# Set by the wrapper, to the version of the extractor that Rime pins.
EXTRACTOR = "RIME_CAMERA_EXTRACTOR"
DIRECTORY = "kernel/rime/camera"
SENSOR, RECEIVER = b"OSCS", b"ODPH"
# File -> how it starts. The names are the ones in the kernel's description of the 7a.
FILES = {"lynx-imx712.bin": SENSOR, "lynx-imx787.bin": SENSOR, "lynx-dcphy.bin": RECEIVER}
# It takes about a minute. This is for one that never ends.
TIMEOUT = 900


def extract(library, work):
    """The settings files made from the camera software, as name -> content. Refuses a version it doesn't know."""
    extractor = os.environ.get(EXTRACTOR)
    if not extractor:
        raise Refused(f"{EXTRACTOR} is not set")
    out = work / "camera"
    out.mkdir()
    source = work / "camera.so"
    source.write_bytes(library)
    for options in (
        ("--sensor", "lynx-imx712", "--no-phy"),
        ("--sensor", "lynx-imx787", "--phy-output", out / "lynx-dcphy.bin"),
    ):
        command = [sys.executable, "-I", Path(extractor), "--hal", source, "-d", out, *options]
        try:
            done = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Refused("the extractor did not finish") from None
        if done.returncode != 0:
            lines = done.stderr.decode(errors="replace").strip().splitlines()
            raise Refused(lines[-1] if lines else "the extractor failed")
    files = {}
    for name, start in FILES.items():
        path = out / name
        files[name] = path.read_bytes() if path.is_file() else b""
        if files[name][:4] != start:
            raise Refused(f"the extractor did not write a sound {name}")
    return files
