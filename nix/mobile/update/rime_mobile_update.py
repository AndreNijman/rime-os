#!/usr/bin/env python3
"""Update a phone that runs Rime, over ssh. Nothing is wiped, and the update before it can be put back.

usage: rime-mobile-update [USER@]HOST [--system DIR] [--boot DIR]
       rime-mobile-update [USER@]HOST --confirm
       rime-mobile-update [USER@]HOST --back

DIR for --system is a system bundle (system.json and system.nar.zst): a new Rime, added beside the running one.
DIR for --boot is a boot set, rescue excluded: the kernel, its device tree and the early-boot ramdisk. Only the images
that differ from the phone's are written, each is read back, and only slot B is touched.
--confirm says that the phone started well with it. Unlocking the phone's screen says the same. Without either, Rime
restarts into fastboot 15 minutes after the start, so that a phone nobody can get into can be put right.
--back undoes the newest update that has not been undone: its boot images and its system.

The phone changes at its next start. A new kernel needs the system made for it, so give both together. The user must be
allowed to run sudo without a password, as Rime's owner is.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

import rime_mobile_images as images

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM_FORMAT = "rime-mobile-system"


class UpdateError(Exception):
    """str() says in one line why the update stopped."""


def fail(message):
    raise UpdateError(message)


def read_system(directory):
    try:
        with open(os.path.join(directory, "system.json"), encoding="utf-8") as f:
            system = json.load(f)
    except (OSError, ValueError) as error:
        fail(f"no usable system.json in {directory}: {error}")
    if not isinstance(system, dict) or set(system) != {"format", "version", "system", "kernel", "sha256"} \
            or not all(isinstance(system[key], str) for key in ("system", "kernel", "sha256")):
        fail("system.json has unknown or missing keys")
    if system["format"] != SYSTEM_FORMAT or system["version"] != 1:
        fail(f"system.json is not {SYSTEM_FORMAT} version 1")
    if not re.fullmatch(r"/nix/store/[0-9a-z]{32}-[0-9A-Za-z+._?=-]+", system["system"]):
        fail("system.json does not name a store path")
    path = os.path.join(directory, "system.nar.zst")
    with open(path, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != system["sha256"]:
            fail("system.nar.zst does not match its sha256")
    return system, path


def kernel_release(directory):
    """What `uname -r` says under a boot set's kernel."""
    with open(os.path.join(directory, "boot.img"), "rb") as f:
        kernel = images.lz4_legacy(images.parse_boot(f.read(), "boot")["kernel"], "boot.img's kernel")
    found = re.search(rb"Linux version (\S+) \(", kernel)
    return found[1].decode("ascii", "replace") if found else fail("boot.img's kernel does not say its version")


class Phone:
    def __init__(self, host, ssh, root):
        self.host, self.ssh = host, ["ssh", *(f"-o{option}" for option in ssh)]
        with open(os.path.join(HERE, "phone.sh"), encoding="utf-8") as f:
            self.script = f.read()
        self.root = root

    def run(self, *command, stdin=subprocess.DEVNULL, check=True):
        """Run one command of phone.sh as root. The script travels as an argument: standard input is the data's."""
        remote = shlex.join(["sudo", "-n", "env", f"RIME_PHONE_ROOT={self.root}", "/run/current-system/sw/bin/bash", "-c",
                             self.script, "phone.sh", *map(str, command)])
        done = subprocess.run([*self.ssh, self.host, remote], stdin=stdin, stdout=subprocess.PIPE, text=True, check=False)
        if done.returncode == 255:
            fail(f"ssh to {self.host} failed")
        if check and done.returncode:
            fail(f"the phone stopped at '{command[0]}'")
        return done


def update(phone, dev, system_dir, boot_dir):
    system = nar = manifest = None
    if system_dir:
        system, nar = read_system(system_dir)
    if boot_dir:
        manifest = images.check_set(boot_dir, device=dev, kind="boot")
    if system and manifest and kernel_release(boot_dir) != system["kernel"]:
        fail(f"the boot set's kernel is {kernel_release(boot_dir)}, and the system is made for {system['kernel']}")

    phone.run("check", dev["compatible"])
    changed = []
    for entry in manifest["images"] if manifest else ():
        name = entry["file"].removesuffix(".img")
        # ssh's own failure is caught in run, so 1 here means a different image.
        if phone.run("same", name, entry["size"], entry["sha256"], check=False).returncode:
            changed.append((name, entry))
    if system:
        print("copying the system", flush=True)
        with subprocess.Popen(["zstd", "-dc", nar], stdout=subprocess.PIPE) as unpack:
            phone.run("import", system["system"], stdin=unpack.stdout)
        if unpack.returncode:
            fail("system.nar.zst did not unpack")
    if not system and not changed:
        print("the phone has these boot images already")
        return
    phone.run("keep")
    try:
        for name, entry in changed:
            print(f"writing {name}_{dev['slot']}", flush=True)
            with open(os.path.join(boot_dir, entry["file"]), "rb") as f:
                phone.run("write", name, entry["size"], entry["sha256"], stdin=f)
        # Last, so that a stop before here leaves the phone with what it had.
        if system:
            phone.run("set", system["system"])
        phone.run("unconfirmed")
    except UpdateError as error:
        print("putting the phone back as it was", file=sys.stderr, flush=True)
        phone.run("back")
        fail(f"{error}; everything is back as it was")
    print("done: the next start runs it. Give --confirm within 15 minutes of that start, or --back to undo it")


def main():
    parser = argparse.ArgumentParser(prog="rime-mobile-update", usage=__doc__.split("usage: ")[1].split("\n\n")[0])
    parser.add_argument("host")
    parser.add_argument("--system")
    parser.add_argument("--boot")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--back", action="store_true")
    parser.add_argument("-o", dest="ssh", action="append", default=[], help="an ssh option, as ssh -o takes it")
    # Where the checks find the phone's device tree; a test machine has none.
    parser.add_argument("--phone-root", default="", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sum((args.back, args.confirm, bool(args.system or args.boot))) != 1:
        parser.error("give --system, --boot or both, or --confirm or --back alone")
    dev = images.load_device()
    phone = Phone(args.host, args.ssh, args.phone_root)
    try:
        if args.confirm:
            phone.run("check", dev["compatible"])
            phone.run("confirm")
        elif args.back:
            phone.run("check", dev["compatible"])
            print(phone.run("back").stdout, end="")
        else:
            update(phone, dev, args.system, args.boot)
    except (UpdateError, images.ImageSetError, OSError) as error:
        sys.exit(f"rime-mobile-update: {error}")


if __name__ == "__main__":
    main()
