"""What the processors did during a start: who ran in each tenth of a second, and what systemd was doing.

Names of programs only, never their arguments. Writes /run/rime-start-trace.txt and ends by itself.
"""
import glob
import os
import sys
import time

HZ = os.sysconf("SC_CLK_TCK")
STEP, ROW = 0.02, 5     # a look every 20 ms, a line every 100 ms


def look():
    seen = {}
    for path in glob.glob("/proc/[0-9]*/stat"):
        try:
            with open(path) as file:
                head, tail = file.read().rsplit(")", 1)
        except OSError:
            continue
        field = tail.split()
        seen[int(head.split(" ", 1)[0])] = (head.split("(", 1)[1], field[0], int(field[11]) + int(field[12]))
    return seen


def waits_in():
    try:
        with open("/proc/1/wchan") as file:
            return file.read() or "0"
    except OSError:
        return "?"


def main(until, out):
    print("seconds since the kernel started | processors busy | systemd: state, where it waited | busiest, % of one", file=out)
    before, at = look(), time.clock_gettime(time.CLOCK_BOOTTIME)
    while at < until:
        states = []
        for _ in range(ROW):
            time.sleep(STEP)
            now = look()
            states.append(now[1][1] + ":" + waits_in())
        end = time.clock_gettime(time.CLOCK_BOOTTIME)
        # The kernel counts in steps of 10 ms, so one line is rough and a run of them is not.
        spent = {pid: (name, ticks - (before[pid][2] if pid in before else 0)) for pid, (name, _, ticks) in now.items()}
        share = lambda ticks: 100 * ticks / HZ / (end - at)
        top = sorted(((ticks, name) for name, ticks in spent.values() if ticks > 0), reverse=True)[:6]
        kinds = sorted(set(states), key=lambda state: -states.count(state))
        print(f"{at:7.2f} {sum(t for _, t in spent.values()) / HZ / (end - at):5.1f}  systemd {share(spent[1][1]):4.0f}% "
              f"{' '.join(f'{states.count(k)}x{k}' for k in kinds)}  | "
              + ", ".join(f"{name} {share(ticks):.0f}" for ticks, name in top), file=out)
        before, at = now, end


if __name__ == "__main__":
    with open(sys.argv[2], "w") as out:
        main(float(sys.argv[1]), out)
