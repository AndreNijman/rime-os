"""Compile a shell's QML and JavaScript ahead of time: compile.py SHELL_DIR UNITS_DIR QMLCACHEGEN

One unit per file, laid out like the shell, for plugin.cpp. A file without one is read from source when the shell
starts, so leaving a file out is always safe. Compiling what quickshell would not run is not: it blanks the lines
between "//@ if" and "//@ endif" depending on the machine, so files with those stay as source.
"""
import concurrent.futures
import os
import subprocess
import sys

# Not part of a running shell.
SKIP = {"tests", "docs", "roadmaps"}


def files(shell):
    for folder, folders, names in os.walk(shell):
        if folder == shell:
            folders[:] = [f for f in folders if f not in SKIP]
        for name in names:
            if name.endswith((".qml", ".js", ".mjs")):
                yield os.path.relpath(os.path.join(folder, name), shell)


def main(shell, units, generator):
    def compile_one(path):
        with open(os.path.join(shell, path), encoding="utf-8") as source:
            if any(line.strip().startswith("//@ if ") for line in source):
                return f"{path}: depends on the machine, left as source"
        unit = os.path.join(units, path + "c")
        os.makedirs(os.path.dirname(unit), exist_ok=True)
        run = subprocess.run([generator, "--only-bytecode", "--bare", "-o", unit, path], cwd=shell, capture_output=True, text=True)
        # Only the units are wanted, not the empty statistics beside them.
        if os.path.exists(unit + ".aotstats"):
            os.remove(unit + ".aotstats")
        if run.returncode:
            raise SystemExit(f"rime-qml-cache: {path} does not compile:\n{run.stderr}")
        return None

    paths = sorted(files(shell))
    with concurrent.futures.ThreadPoolExecutor(int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count()) as pool:
        left = [note for note in pool.map(compile_one, paths) if note]
    print(*left, sep="\n")
    print(f"rime-qml-cache: compiled {len(paths) - len(left)} of {len(paths)} files")
    if len(left) * 10 > len(paths):
        raise SystemExit("rime-qml-cache: more than a tenth of the shell is left as source")


main(*sys.argv[1:])
