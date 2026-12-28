"""Fail unless every option the fragments ask for has that value in the final .config (later fragments win).

usage: check-config.py CONFIG --drops FILE FRAGMENT...
FILE lists options allowed to be missing, one per line; one that is present after all is an error too.
"""
import re
import sys


def read(path):
    values = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if m := re.fullmatch(r"(CONFIG_\w+)=(.*)", line):
                values[m[1]] = m[2]
            elif m := re.fullmatch(r"# (CONFIG_\w+) is not set", line):
                values[m[1]] = "n"
    return values


def main(argv):
    config, flag, drops_file, *fragments = argv
    if flag != "--drops" or not fragments:
        sys.exit(__doc__)
    final = read(config)
    with open(drops_file, encoding="utf-8") as f:
        drops = set(f.read().split())
    wanted = {}
    for fragment in fragments:
        got = read(fragment)
        if not got:
            sys.exit(f"FATAL: {fragment} sets no option")
        wanted.update(got)
    bad = []
    for option, value in sorted(wanted.items()):
        actual = final.get(option, "n")
        if (actual != value) != (option in drops):
            why = "listed as dropped, but it is set" if option in drops else f"wanted {value}, got {actual}"
            bad.append(f"  {option}: {why}")
    bad += [f"  {option}: listed as dropped, but no fragment sets it" for option in sorted(drops - set(wanted))]
    if bad:
        sys.exit("FATAL: the final .config is not what the fragments ask for:\n" + "\n".join(bad))
    print(f"{len(wanted)} requested options, {len(drops)} expected drops: all as asked")


main(sys.argv[1:])
