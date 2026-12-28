#!/usr/bin/env python3
"""Write drivers/soc/samsung/gs201-sleep-tables.h from Google's GPL sources.

The register lists that a Tensor G2 needs around SYS_SLEEP are published in
Google's gs kernel modules (cal-if/gs201, android-gs-lynx-6.1-android16). This
keeps the two in step: run it to write the header, or with --check to compare
an existing one.

    gen-gs201-sleep.py flexpmu_cal_system_gs201.h flexpmu_cal_local_gs201.h OUT
"""

import re
import sys

PMU = 0x18060000
U32 = 0xFFFFFFFF
SEQ = re.compile(
    r"struct pmucal_seq (\w+)\[\] = \{(.*?)\n\};", re.S)
DESC = re.compile(r"PMUCAL_SEQ_DESC\((.*?)\),\s*(?=PMUCAL_SEQ_DESC|$)", re.S)

# Sequences whose block may be off: (table, sequence, PMU status register).
LOCAL = [("hsi0", 0x2084), ("hsi2", 0x2184), ("dpu", 0x2204), ("disp", 0x2284)]


def number(text):
    """Evaluate the only expressions Google's generator writes: N, N << N, |."""
    text = text.replace("(", " ").replace(")", " ")
    total = 0
    for part in text.split("|"):
        left, _, shift = part.partition("<<")
        total |= int(left, 0) << (int(shift, 0) if shift else 0)
    return total & U32


def sequences(path):
    out = {}
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    for name, body in SEQ.findall(text):
        rows = []
        for raw in DESC.findall(body.strip()):
            fields = [f.strip() for f in raw.split(",")]
            if len(fields) != 10:
                raise SystemExit(f"{name}: cannot read entry: {raw!r}")
            kind = fields[0].removeprefix("PMUCAL_")
            rows.append((kind, fields[1].strip('"'),
                         *(number(f) for f in fields[2:])))
        if len(rows) != body.count("PMUCAL_SEQ_DESC("):
            raise SystemExit(f"{name}: read {len(rows)} entries of "
                             f"{body.count('PMUCAL_SEQ_DESC(')}")
        out[name] = rows
    return out


def save_rows(rows, guard=0):
    """Registers to put back. Plain READ entries are only logged by Google."""
    only_if = 0
    for kind, name, base, off, mask, val, cbase, coff, cmask, cval in rows:
        cond = guard
        if kind in ("READ", "COND_READ"):
            continue
        if kind == "CHECK_SKIP":
            # Skips the wait that follows when these bits read as val.
            if val:
                raise SystemExit(f"{name}: unexpected skip value")
            only_if = mask
            continue
        if kind == "WAIT":
            op, skip, only_if = "GS201_WAIT", only_if, 0
        elif kind in ("SAVE_RESTORE", "COND_SAVE_RESTORE"):
            op, skip, val = "GS201_SAVE", 0, 0
            if not guard and kind == "COND_SAVE_RESTORE":
                if cbase != PMU or cmask != 1 or cval != 1:
                    raise SystemExit(f"{name}: unexpected condition")
                cond = coff
        else:
            raise SystemExit(f"{name}: unexpected {kind} in a save list")
        yield (f"\t{{ {op}, 0x{base + off:08x}, 0x{mask:08x}, 0x{val:08x}, "
               f"0x{skip:08x}, 0x{cond:04x} }}, /* {name} */")


def write_rows(rows):
    ops = {"WRITE": "GS201_WRITE", "COND_WRITE": "GS201_WRITE",
           "SET_BIT_ATOMIC": "GS201_SET_BIT", "CLEAR_PEND": "GS201_CLEAR_PEND"}
    for kind, name, base, off, mask, val, cbase, coff, cmask, cval in rows:
        cond = src = 0
        if kind == "CLEAR_PEND":
            # reg = (pending & cond_mask) & mask
            src, mask = cbase + coff, mask & cmask
            val = 0
        elif kind == "COND_WRITE":
            if cbase != PMU or cmask != 1 or cval != 1:
                raise SystemExit(f"{name}: unexpected condition")
            cond = coff
        yield (f"\t{{ {ops[kind]}, 0x{base + off:08x}, 0x{mask:08x}, "
               f"0x{val:08x}, 0x{src:08x}, 0x{cond:04x} }}, /* {name} */")


def build(system_path, local_path):
    system, local = sequences(system_path), sequences(local_path)
    lines = [
        "/* SPDX-License-Identifier: GPL-2.0-only */",
        "/*",
        " * Registers to keep over SYS_SLEEP on the Google Tensor G2 (gs201).",
        " *",
        " * Copyright (c) 2021 Samsung Electronics Co., Ltd.",
        " *",
        " * Generated from flexpmu_cal_system_gs201.h and flexpmu_cal_local_gs201.h",
        " * in Google's gs kernel modules by gen-gs201-sleep.py. Do not edit.",
        " */",
        "",
        "/* { op, address, mask, value and gate of a wait, PMU status or 0 } */",
        "static const struct gs201_sleep_save gs201_sleep_saves[] = {",
        *save_rows(system["save_sleep"]),
        "};",
    ]
    for block, status in LOCAL:
        found = {r[2] + r[3] for r in local[block + "_status"]}
        if found != {PMU + status}:
            raise SystemExit(f"{block}: status register is {found}")
        lines += ["", f"/* {block}: stock turns this block off before it sleeps */",
                  f"static const struct gs201_sleep_save gs201_sleep_{block}[] = {{",
                  *save_rows(local[block + "_save"], status), "};"]
    # Only the PMU's own settings: how long to wait for rails and the TCXO.
    timing = [r for r in system["pmucal_lpm_init"] if r[2] == PMU]
    for title, name, rows in (
        ("Rail and oscillator settling times, used on the way up",
         "timing", timing),
        ("Last writes before the PSCI call", "enter", system["enter_sleep"]),
        ("First writes after a real sleep", "exit", system["exit_sleep"]),
        ("First writes when the firmware turned the sleep down",
         "early", system["early_sleep"]),
    ):
        lines += ["", f"/* {title} */",
                  f"static const struct gs201_sleep_write gs201_sleep_{name}[] = {{",
                  *write_rows(rows), "};"]
    return "\n".join(lines) + "\n"


def main(argv):
    check = "--check" in argv
    args = [a for a in argv if a != "--check"]
    if len(args) != 3:
        raise SystemExit(__doc__)
    text = build(args[0], args[1])
    if not check:
        with open(args[2], "w", encoding="utf-8") as handle:
            handle.write(text)
        return
    with open(args[2], encoding="utf-8") as handle:
        if handle.read() != text:
            raise SystemExit(f"{args[2]} differs from Google's tables")
    print(f"{args[2]} matches Google's tables")


main(sys.argv[1:])
