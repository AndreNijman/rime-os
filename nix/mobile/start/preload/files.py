"""files.py PACKAGE... : the files each app maps when it opens, one per line: its programs, and the libraries they need.

Read from the files themselves, so it works for another processor's programs. What an app opens by name later (plugins,
typelibs) is only found inside its own package.
"""
import os, re, sys
from elftools.elf.elffile import ELFFile

STORE = re.compile(rb"/nix/store/[a-z0-9]{32}-[^\s\"':;$)]+")
found, todo = {}, []


def add(path):
    path = os.path.realpath(path)
    if path not in found and os.path.isfile(path):
        found[path] = None
        todo.append(path)


for package in sys.argv[1:]:
    for folder in "bin", "libexec", "lib", "share":
        for at, _, names in os.walk(os.path.join(package, folder), followlinks=folder == "bin"):
            for name in names:
                if folder in ("bin", "libexec") or ".so" in name or name.endswith((".gresource", ".typelib", ".asar", ".node")):
                    add(os.path.join(at, name))

while todo:
    path = todo.pop()
    with open(path, "rb") as f:
        if f.read(4) != b"\x7fELF":
            # Data, or a wrapper: then the program it ends in.
            f.seek(0)
            if os.path.getsize(path) < 1 << 16:
                for other in STORE.findall(f.read()):
                    other = os.fsdecode(other)
                    if re.search(r"/(bin|libexec|libexec/[^/]+|lib/[^/]+)/[^/]+$", other) and "/bash" not in other:
                        add(other)
            continue
        # Firefox, Chromium and Electron keep the rest of themselves beside the program.
        for name in ("omni.ja", "browser/omni.ja", "resources.pak", "chrome_100_percent.pak", "chrome_200_percent.pak",
                     "icudtl.dat", "v8_context_snapshot.bin", "snapshot_blob.bin", "locales/en-US.pak"):
            add(os.path.join(os.path.dirname(path), name))
        dynamic = ELFFile(f).get_section_by_name(".dynamic")
        tags = list(dynamic.iter_tags()) if dynamic else []
        # A binary wrapper names its program in its data.
        if os.path.getsize(path) < 1 << 18 and "/bin/" in path:
            f.seek(0)
            for other in re.findall(rb"/nix/store/[a-z0-9]{32}-[^\0\s\"':]+/(?:bin|libexec|libexec/[^\0\s\"':/]+)/[^\0\s\"':/]+", f.read()):
                add(os.fsdecode(other))
    where = [d.replace("$ORIGIN", os.path.dirname(path))
             for t in tags if t.entry.d_tag in ("DT_RUNPATH", "DT_RPATH")
             for d in (getattr(t, "runpath", "") or getattr(t, "rpath", "")).split(":") if d]
    for tag in tags:
        if tag.entry.d_tag == "DT_NEEDED":
            for d in where:
                if os.path.exists(os.path.join(d, tag.needed)):
                    add(os.path.join(d, tag.needed))
                    break

print("\n".join(sorted(found)))
