import argparse
import sys

from . import backup, firmware, flasher, rescue
from .common import Refused


def ssh_options(command):
    command.add_argument("--identity", metavar="FILE", help="the SSH private key to use, and no other")
    command.add_argument("--known-hosts", metavar="FILE",
                         help="record the phone's SSH host key here; use a new file each time the rescue boots")


def parser():
    top = argparse.ArgumentParser(prog="rime-mobile-provision", description="Prepare a Pixel 7a for Rime Mobile.")
    commands = top.add_subparsers(dest="command", required=True)

    p = commands.add_parser("firmware", help="take the firmware out of your Google factory image")
    p.add_argument("factory", help="the lynx factory image zip, as downloaded from Google")
    p.add_argument("output", help="a new directory")
    p.add_argument("--sha256", help="Google's published checksum, if the file was renamed")

    p = commands.add_parser("backup", help="copy the phone's radio and calibration partitions, read-only")
    p.add_argument("host", help="Linux running on the phone, for ssh: root@ADDRESS")
    p.add_argument("output", help="a new directory; keep it private, it holds the phone's IMEI")
    p.add_argument("--serial", help="the serial fastboot shows, if the phone does not report it")
    ssh_options(p)

    p = commands.add_parser("verify", help="check a backup, and with --phone compare the phone with it")
    p.add_argument("backup")
    p.add_argument("--phone", metavar="HOST", help="Linux running on the phone, for ssh: root@ADDRESS")
    ssh_options(p)

    p = commands.add_parser("flash", help="write an image set to slot b; a dry run unless --write is given")
    p.add_argument("images", help="the image set's directory")
    p.add_argument("--stock", required=True, help="stock.json from the firmware command")
    p.add_argument("--backup", required=True, help="this phone's backup")
    p.add_argument("--backup-is-current", action="store_true",
                   help="stock Android has not started since the backup was taken or last passed verify --phone")
    p.add_argument("--serial", required=True, help="the phone's serial, as fastboot devices shows it")
    p.add_argument("--slot-b-bootloader", metavar="VERSION", help="the bootloader version you read from slot b")
    p.add_argument("--reinstall", action="store_true", help="slot b is in use and holds Rime")
    p.add_argument("--keep-userdata", action="store_true", help="write only the five boot images")
    p.add_argument("--rescue", metavar="HOST",
                   help="write from the RAM rescue over SSH (root@ADDRESS) instead of with fastboot, and read it all back")
    ssh_options(p)
    p.add_argument("--write", action="store_true", help="really write, after asking for the serial number")
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "firmware":
            firmware.extract(args.factory, args.output, args.sha256)
        elif args.command == "backup":
            backup.take(backup.Phone(args.host, args.identity, args.known_hosts), args.output, args.serial)
            print(f"Backup verified: {args.output}. It holds this phone's IMEI: keep it private, and keep a second copy.")
        elif args.command == "verify":
            if args.phone is None:
                manifest = backup.verify(args.backup)
                print(f"Good: {len(manifest['partitions'])} partitions of phone {manifest['serial']}")
            elif not backup.compare(backup.Phone(args.phone, args.identity, args.known_hosts), args.backup):
                raise Refused("the phone's protected partitions differ from the backup")
        elif args.rescue is not None:
            if args.slot_b_bootloader or args.reinstall or args.backup_is_current:
                raise Refused(
                    "--slot-b-bootloader, --reinstall and --backup-is-current are for fastboot: "
                    "with --rescue the phone itself shows these"
                )
            rescue.install(
                rescue.Rescue(args.rescue, args.identity, args.known_hosts), args.images, args.stock, args.backup,
                args.serial, keep_userdata=args.keep_userdata, write=args.write,
            )
        else:
            if args.identity or args.known_hosts:
                raise Refused("--identity and --known-hosts only go with --rescue")
            flasher.flash(
                args.images, args.stock, args.backup, args.serial, slot_b_bootloader=args.slot_b_bootloader,
                reinstall=args.reinstall, backup_is_current=args.backup_is_current, keep_userdata=args.keep_userdata, write=args.write,
            )
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
