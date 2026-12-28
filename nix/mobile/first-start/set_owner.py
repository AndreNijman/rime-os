#!/usr/bin/env python3
"""Put the phone owner's account into a Rime Mobile image set, before it is flashed.

usage: rime-mobile-set-owner SET NAME --ssh-key FILE.pub [--ssh-key …]

SET is a writable image set (docs/mobile/images.md); its rootfs.img and manifest.json are changed in place. The PIN is
asked for, or read from standard input when that is not a terminal. Only its hash goes into the image, but a PIN is
short enough to guess from its hash: keep the set private and delete it once the phone runs. The phone's first start
makes the account and removes these files (module.nix).
"""
import argparse
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

import rime_mobile_images as images

OWNER = "/var/lib/rime-mobile-owner"


def fail(message):
    sys.exit(f"rime-mobile-set-owner: {message}")


def read_pin():
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    pin = getpass.getpass("PIN for the phone: ")
    if getpass.getpass("Again: ") != pin:
        fail("the two PINs differ")
    return pin


def debugfs(image, commands):
    """debugfs exits 0 whatever happens, so the caller reads back what it wrote."""
    subprocess.run(["debugfs", "-w", "-f", "-", image], input="\n".join(commands) + "\n", text=True, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def show(image, command):
    return subprocess.run(["debugfs", "-R", command, image], check=True, capture_output=True).stdout


def main():
    parser = argparse.ArgumentParser(usage=__doc__.split("usage: ")[1].splitlines()[0])
    parser.add_argument("set")
    parser.add_argument("name")
    parser.add_argument("--ssh-key", action="append", required=True)
    args = parser.parse_args()

    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", args.name) or args.name == "root":
        fail(f"{args.name!r} cannot be an account name")
    keys = []
    for path in args.ssh_key:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
        if "\n" in key or not re.match(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-\S+|sk-\S+) [A-Za-z0-9+/]+=*( |$)", key):
            fail(f"{path} is not one ssh public key")
        keys.append(key)
    try:
        manifest = images.check_set(args.set)
    except images.ImageSetError as error:
        fail(error)
    root = os.path.join(args.set, images.ROOT_FILE)
    if b"Inode:" in show(root, f"stat {OWNER}"):
        fail("this set already has an owner; start from a fresh one")

    pin = read_pin()
    # The lock screen's keypad has digits only.
    if not re.fullmatch(r"[0-9]{4,16}", pin):
        fail("the PIN must be 4 to 16 digits")
    hashed = subprocess.run(["mkpasswd", "-m", "yescrypt", "-s"], input=pin, text=True, check=True, capture_output=True).stdout.strip()
    if not hashed.startswith("$y$"):
        fail("mkpasswd gave no yescrypt hash")

    files = {"name": args.name, "password-hash": hashed, "authorized_keys": "\n".join(keys)}
    with tempfile.TemporaryDirectory() as work:
        parents = [p for p in ("/var", "/var/lib") if b"Inode:" not in show(root, f"stat {p}")]
        commands = [f"mkdir {p}" for p in [*parents, OWNER]]
        commands.append(f"set_inode_field {OWNER} mode 040700")
        for name, content in files.items():
            source = os.path.join(work, name)
            with open(source, "w", encoding="utf-8") as f:
                f.write(content + "\n")
            commands.append(f"write {source} {OWNER}/{name}")
            # write copies the file's owner on this computer
            commands += [f"set_inode_field {OWNER}/{name} {field} {value}" for field, value in (("mode", "0100600"), ("uid", 0), ("gid", 0))]
        debugfs(root, commands)
    for name, content in files.items():
        if show(root, f"cat {OWNER}/{name}").decode() != content + "\n":
            fail(f"{name} did not reach the image; do not flash this set")
    if subprocess.run(["e2fsck", "-f", "-n", root], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode:
        fail("the root image is damaged; do not flash this set")

    entry = next(i for i in manifest["images"] if i["file"] == images.ROOT_FILE)
    with open(root, "rb") as f:
        entry["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    path = os.path.join(args.set, images.MANIFEST)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    os.replace(path + ".new", path)
    images.check_set(args.set)
    print(f"{args.set} now makes the account {args.name!r} on its first start")


if __name__ == "__main__":
    main()
