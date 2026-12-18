"""verdict.py OUT: one PASS/FAIL row per boot of boots.sh, from positive serial markers only.

Writes OUT/results.tsv, OUT/boot<N>.check.json (the checker's JSON as printed) and OUT/boot<N>.eventlog.bin.
Exit 0 iff every boot passes.
"""
import base64
import json
import os
import re
import sys

OUT = sys.argv[1]
GAME_TITLE = "game kernel, anti-cheat"
GAME_REL = "7.3.8-ogc1.1.fc45.x86_64"
KEYS = ["secure-boot", "tpm", "kernel", "modules", "sig-enforce", "mok", "measured-boot", "iommu", "lockdown",
        "kexec", "bpf-lsm"]


def marker(text, name):
    # Not anchored at the line start: the first marker of a boot can follow the firmware's last bytes on that line.
    m = re.search(r"RIME-ACN: " + re.escape(name) + r"(.*)$", text, re.M)
    return m.group(1).strip() if m else None


def parse(n):
    p = os.path.join(OUT, f"boot{n}.serial.txt")
    text = open(p, errors="replace").read() if os.path.exists(p) else ""
    st = marker(text, "stage-2 reached:")
    d = {"text": text, "done": "RIME-ACN: DONE" in text, "stage2": st}
    m = re.search(r"entry=\[([^\]]*)\] uname=(\S+)", st or "")
    d["entry"], d["uname"] = (m.group(1), m.group(2)) if m else (None, None)
    d["lockdown"] = marker(text, "lockdown:")
    js = re.search(r"RIME-ACN-JSON: (.*)$", text, re.M)
    d["check"] = None
    if js:
        try:
            d["check"] = json.loads(js.group(1))
        except ValueError:
            d["check"] = None
        with open(os.path.join(OUT, f"boot{n}.check.json"), "w") as f:
            f.write(js.group(1) + "\n")
    ev = re.search(r"^RIME-ACN: EVENTLOG-BEGIN\n(.*?)^RIME-ACN: EVENTLOG-END", text, re.M | re.S)
    if ev:
        with open(os.path.join(OUT, f"boot{n}.eventlog.bin"), "wb") as f:
            f.write(base64.b64decode("".join(ev.group(1).split())))
    for k in ("boot-once rc=", "cancel rc=", "forced rc=", "hook rc=", "boot.env now:", "boot.env:",
              "boot.env before the hook:", "entries:", "fallback lines left:"):
        d[k] = marker(text, k)
    d["shim_refused"] = "bad shim signature" in text
    d["press_any_key"] = "Press any key" in text
    d["falling_back"] = "Falling back" in text
    d["hook_lines"] = re.findall(r"RIME-ACN: hook\| (.*)$", text, re.M)
    return d


def fails(check):
    return {c["key"]: (c["result"], c["detail"]) for c in check["checks"] if c["result"] != "pass"}


rows, ok_all = [], True
SEQ = os.environ.get("SEQ", "oneshot")
b = {n: parse(n) for n in (1, 2, 3, 4)}


def row(n, what, ok, why):
    global ok_all
    ok_all &= ok
    secs = open(os.path.join(OUT, f"boot{n}.seconds")).read().strip() if os.path.exists(
        os.path.join(OUT, f"boot{n}.seconds")) else "?"
    rows.append(f"{'PASS' if ok else 'FAIL'}\tboot{n}\t{what}\t{why}\t{secs}s")


def grub_text(d):
    """What GRUB and shim printed before the kernel: the serial text up to the first kernel line."""
    t = d["text"]
    i = t.find("Linux version")
    return t[:i] if i >= 0 else t


def oneshot_seq():
    d = b[1]
    ok = (d["done"] and d["entry"] == "default" and d["uname"] != GAME_REL and "[integrity]" not in (d["lockdown"] or "")
          and d["check"] is not None and d["check"]["ready"] is False and d["boot-once rc="] == "0")
    row(1, "default entry by default; checker not ready; boot-once", ok,
        f"entry={d['entry']} uname={d['uname']} lockdown={d['lockdown']} "
        f"ready={d['check'] and d['check']['ready']} fails={sorted(fails(d['check'])) if d['check'] else None} "
        f"boot-once rc={d['boot-once rc=']}")

    d = b[2]
    ok = (d["done"] and d["entry"] == GAME_TITLE and d["uname"] == GAME_REL and d["check"] is not None
          and d["check"]["ready"] is True and all(any(c["key"] == k and c["result"] == "pass" for c in d["check"]["checks"])
                                                 for k in KEYS)
          # a module only Universal Blue signed is loaded and counted: the MOK-trusted module path works
          and any(c["key"] == "modules" and "by 'ublue kernel'" in c["detail"] for c in d["check"]["checks"]))
    row(2, "the one-shot starts the game entry with no key pressed; every requirement passes", ok,
        f"entry={d['entry']} uname={d['uname']} lockdown={d['lockdown']} "
        f"ready={d['check'] and d['check']['ready']} fails={fails(d['check']) if d['check'] else None}")

    d = b[3]
    ok = (d["done"] and d["entry"] == "default" and d["uname"] != GAME_REL and d["boot-once rc="] == "0"
          and d["cancel rc="] == "0")
    row(3, "the one-shot was consumed: default entry again; boot-once then cancel", ok,
        f"entry={d['entry']} uname={d['uname']} boot-once rc={d['boot-once rc=']} cancel rc={d['cancel rc=']}")

    d = b[4]
    ok = d["done"] and d["entry"] == "default" and d["uname"] != GAME_REL
    row(4, "after cancel the default entry starts", ok, f"entry={d['entry']} uname={d['uname']}")


def fallback_seq():
    """Universal Blue's certificate not enrolled. Boot 1 leaves rime_oneshot=anticheat pending; at boot 2 GRUB clears
    it, picks the game entry, shim refuses the kernel, and `set fallback=` must take GRUB to the default entry with no
    key pressed. Boot 3 leaves it pending again and runs the hook, which under Secure Boot without the key leaves the
    game entry out and must clear the variable. Boot 4: nothing pending."""
    d = b[1]
    row(1, "default entry; rime_oneshot=anticheat left pending (the key is not enrolled)",
        d["done"] and d["entry"] == "default" and d["forced rc="] == "0",
        f"entry={d['entry']} forced rc={d['forced rc=']} boot.env now={d['boot.env now:']}")
    d = b[2]
    g = grub_text(d)
    row(2, "the pending game entry is refused by shim and GRUB falls back to the default entry, unattended",
        d["done"] and d["entry"] == "default" and d["uname"] != GAME_REL and d["shim_refused"]
        and "rime_oneshot=anticheat" not in (d["boot.env:"] or ""),
        f"entry={d['entry']} shim refused={d['shim_refused']} 'Falling back' printed={'Falling back' in g} "
        f"'Press any key' printed={'Press any key' in g} boot.env at stage 2={d['boot.env:']}")
    d = b[3]
    row(3, "a pending one-shot the rewritten menu leaves out is cleared by the hook",
        d["done"] and d["entry"] == "default" and d["hook rc="] == "0"
        and any("left out of the menu" in l for l in d["hook_lines"])
        and any("cleared the pending one-shot start of 'anticheat'" in l for l in d["hook_lines"])
        and "rime_oneshot=anticheat" not in (d["boot.env now:"] or "")
        and "anticheat" not in (d["entries:"] or ""),
        f"hook rc={d['hook rc=']} hook said={d['hook_lines']} boot.env before={d['boot.env before the hook:']} "
        f"after={d['boot.env now:']} entries={d['entries:']}")
    d = b[4]
    row(4, "the default entry starts; nothing pending", d["done"] and d["entry"] == "default"
        and "rime_oneshot=anticheat" not in (d["boot.env:"] or ""), f"entry={d['entry']} boot.env={d['boot.env:']}")


def nofallback_seq():
    """The mutant: the same pending one-shot, the menu without `set fallback=`. PASS means the mutant is killed: boot 2
    did NOT reach the default entry unattended within the timeout."""
    d = b[1]
    row(1, "default entry; rime_oneshot=anticheat pending; fallback lines removed",
        d["done"] and d["forced rc="] == "0" and d["fallback lines left:"] == "0",
        f"entry={d['entry']} forced rc={d['forced rc=']} fallback lines left={d['fallback lines left:']}")
    d = b[2]
    g = grub_text(d)
    row(2, "mutant killed: without fallback the start does not reach the default entry unattended",
        not d["done"], f"stage2={d['stage2']} shim refused={d['shim_refused']} "
        f"'Press any key' printed={'Press any key' in g} last GRUB text={g.strip()[-200:]!r}")


{"oneshot": oneshot_seq, "fallback": fallback_seq, "nofallback": nofallback_seq}[SEQ]()

with open(os.path.join(OUT, "results.tsv"), "w") as f:
    f.write("\n".join(rows) + "\n")
print("\n".join(rows))
sys.exit(0 if ok_all else 1)
