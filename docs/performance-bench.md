# Measuring performance

`tools/perf-bench` compares two states of one machine, A and B, and says whether the difference is
real. It is Python with no dependencies, runs from a checkout and is not part of the image.

`rime perf` answers a different question: what the machine is doing right now.

## Run it

```sh
python3 -I tools/perf-bench manifest                     # describe this machine, change nothing
python3 -I tools/perf-bench workload fsync seconds=20    # one workload alone
python3 -I tools/perf-bench run spec.json --out ~/bench/dirty-limit --dry-run
python3 -I tools/perf-bench run spec.json --out ~/bench/dirty-limit --revision "$(git rev-parse HEAD)"
python3 -I tools/perf-bench analyse ~/bench/dirty-limit/session.jsonl
```

A spec is written before the run. `analyse` takes the primary metric from the session file, so it
cannot be changed after seeing the result.

```json
{
  "experiment": "dirty-limit-256m",
  "hypothesis": "A lower dirty limit shortens fsync during a large write",
  "scenario": "4 KiB fsync beside a paced stream",
  "primary": {"metric": "fsync_latency", "unit": "ms", "reducer": "p95", "direction": "lower", "min_effect": 10},
  "pairs": 10, "trials": 1, "warmups": 1, "settle_s": 10, "timeout_s": 120, "seed": null,
  "workload": {"name": "fsync", "params": {"seconds": 40}},
  "arms": {
    "A": {"label": "1 GiB"},
    "B": {"label": "256 MiB", "setup": ["./set-limit", "256M"], "teardown": ["./set-limit", "1G"]}
  },
  "guards": {"power": "ac", "min_available_mib": 4096, "max_memory_full_avg10": 5}
}
```

- `min_effect` is in percent of A (in the metric's unit when the change is absolute). A gain below
  it is inconclusive. A loss is reported however small.
- Each two pairs hold one AB and one BA in random order. A null `seed` draws one; the session records it.
- An arm can also set `env` and its own workload `params`. `PERF_BENCH_ARM` holds the arm's name. An
  arm with a `setup` must have a `teardown`. If either fails, the session stops.
- The session stops when memory runs short, memory pressure rises or the power source is not the
  one asked for. On `ac`, a battery that discharges while plugged in also stops it. The guards are
  checked every second. Set one to `null` to turn it off.
- The runner does not raise its own privileges and does not span a reboot.

Exit status of `run`: 0 finished, 3 aborted, 1 a bad spec. An aborted session keeps its data and is
analysed as invalid. `stderr.log` beside the session holds what the workloads printed. It may
contain private paths; the session file has your home directory replaced by `~`.

## Workloads

| Name | Primary metric | What it does | Main parameters |
|---|---|---|---|
| `wake` | `wake_latency` | How late a 1 ms timer wakes among CPU hogs | `seconds`, `threads`, `busy`, `tool` |
| `launch` | `launch_cold`, `launch_warm` | Starts a command with its files evicted, then again warm | `argv`, `count`, `until`, `evict` |
| `memory` | `mem_step_time`, `mem_touch_latency` | Grows past `memory.high` in a systemd scope | `high_mib`, `steps` |
| `fsync` | `fsync_latency` | 4 KiB fsyncs beside a paced stream of writes | `dir`, `seconds`, `budget_mib` |
| `compile` | `compile_wall` | Compiles generated C files, the same everywhere | `units`, `functions`, `jobs` |
| `idle` | counters only | Waits, for battery runs | `seconds` |
| `mangohud` | `frame_time` | Reads a finished frame log | `csv` |

Limits worth knowing:

- `launch` times a process, to its exit or its first output. It does not see a window. Pages of a
  library that another program has mapped cannot be evicted, so cold is a lower bound. Nothing
  drops the global page cache.
- `memory` needs free swap for half of `high_mib`, and says it is unavailable without it.
- `fsync` writes `budget_mib` (4 GiB by default) to the disk on every run.
- `wake` uses its own small C program, built on first use. `tool=cyclictest` uses rt-tests when it is
  installed, but cyclictest skips the periods a late wake-up covered, and a run that loses over
  1% of its wake-ups is invalid.

### Games

Log every frame with MangoHud (`log_interval=0`), then:

```sh
python3 -I tools/perf-bench mangohud run1.csv
python3 -I tools/perf-bench session-from-mangohud spec.json plan.json --out ~/bench/game
```

`plan.json` holds `host`, `schedule` (`["AB", "BA", …]`, the order you really played) and `runs`, each
with `pair`, `arm`, `csv` and, if you saved one, `manifest`. Paths are relative to the plan. A log
sampled at an interval is refused, because it misses the slow frames.

## Reading the result

| Verdict | Meaning |
|---|---|
| improved | The whole 95% interval is on the better side, and B did not fail more often than A |
| regressed | The whole interval is on the worse side |
| inconclusive | The interval includes no change, there are fewer than 5 pairs, or the gain is too small |
| invalid | The evidence is damaged: lost events, a counter reset, mixed hosts, clocks, tools or units, a configuration that changed within an arm, or over 20% of pairs incomplete |

- A positive change is always an improvement. It is a percentage of A, or absolute for every pair
  when any A is zero or at most `near_zero`.
- Each run becomes one number, then whole pairs are resampled. The interval is an expanded
  percentile bootstrap, because a plain one is too narrow for few pairs.
- Quantiles are Hyndman-Fan type 7. p95 needs 200 observations in a run, p99 and the slowest-1%
  mean need 1000, p99.9 needs 10000.
- FPS is frames over elapsed time. A stutter is a frame over twice the median of the 60 before it
  and at least 4 ms longer; neighbouring long frames count once.
- Other metrics are listed without a verdict. Several can move by chance.

### Processor energy

`package_energy` (`uJ`, `sum`, `lower`) is what the processor package used during a run, from its RAPL counter. It can
be read on AC, by root only, so run the whole session with `sudo`; without root a spec that names it fails. Every
command in the spec then runs as root: read the spec first, and never do this with one you do not trust.

The counter covers everything that runs on the processor, not only the workload, so the machine has to be quiet. It
leaves out the screen, the disk and the radios, so it can show that a processor setting saves energy but not how much
longer a battery lasts. The other arm must do the same work in the same time: use `idle`, or a paced workload. Keep a run
under two minutes, because the counter wraps and a longer run is not measured.

### Battery

Set `guards.power` to `battery`, use `battery_energy` (`uWh`, `sum`, `lower`) as the primary metric, add
`"battery": {"endpoint": "energy", "gauge_step": 10000}` to the spec, then run
`python3 -I tools/perf-bench battery session.jsonl`.

It passes only when the one-sided 95% upper bound on the extra energy, with two gauge steps added,
is at most zero. "No significant difference" is `unresolved`, not a pass. Runs of unequal length or
service are refused. `gauge_step` is the smallest change your gauge reports; look at `energy_now`
over a few minutes. A battery that reports charge instead of energy is recorded as unavailable.

## Replay without hardware

```sh
python3 -I tools/perf-bench replay     # the committed fixtures and their expected verdicts
./tests/test-perf-bench.sh             # what CI runs: unit tests, replay, mutants
```

The fixtures are invented data. After changing `tests/make_fixtures.py`, run it to rewrite them.

## Add a workload

1. Add its metrics to `METRICS` in `schema.py`: unit, better direction, default summary.
2. Write a generator in `workloads.py` that yields `sample(metric, source, values, stamps)`, and add it
   to `WORKLOADS`. Raise `Unavailable` where it cannot run. Keep it near a minute, bound what it
   allocates and writes, and clean up in a `finally`.
3. Put anything that changes what is measured, such as a tool or its version, in `source`. The
   analyser refuses to compare two sources.
4. Test the parsing with a fixed input.

For a one-off, set `workload.argv` in the spec to a program that prints the same JSON lines.

## Feeding a regression gate

Do not gate on timings from shared CI runners. The neighbours, the CPU model and the clock change
between runs, so a threshold either fails at random or is too loose to catch anything. CI tests
the analyser on fixtures and measures nothing.

A gate needs a machine kept for it:

1. One host, on AC, idle, at a steady temperature, with the guards on. Keep a separate history per
   `config_hash`; a new kernel or setting starts a new series.
2. First run A against A with the same spec, several times. If that is not inconclusive nearly
   every time, the setup is not fit to gate on. Its spread also tells you how many pairs you need.
3. Then run the released revision as A and the candidate as B in the same session. Do not
   compare with a stored number from another day.
4. Give the gate the session file: `analyse --fail-on regressed,invalid session.jsonl` exits 1 on
   either. Treat inconclusive as "not shown", and rerun a regression in a fresh session before
   blocking on it.
5. Keep the session files with the revision. Leave them out of Git.
