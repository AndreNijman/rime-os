# Swap: zram alone, without zswap

Rime swaps to zram: a block device that holds pages compressed with zstd in memory. The kernel is built
with `CONFIG_ZSWAP_DEFAULT_ON=y`, which adds a second compressed pool in front of it. Pages were kept in
that pool first and written on to zram when it was full, compressed again. `files/system/tmpfiles.d/rime-zswap.conf`
turns zswap off at boot in both editions.

## Measured, 2026-12-30

A ThinkPad L16 (Ryzen 7 PRO 250) on AC, in a 2 GiB guest with 4 CPUs, running Rime's 7.2.11 kernel with
zram and Rime's swap settings. Each run boots the guest, fills memory that compresses about 3:1, then
touches pages, 90 % of them in one third. A is zswap on, B is off; pairs in random order,
`tools/perf-bench`, change of the mean step time. The criteria were written down before the run.

| Memory used | Pairs | A | B | B is faster by | 95 % interval |
|---|---|---:|---:|---:|---|
| 1.1 x RAM | 12 | 143.7 ms | 112.4 ms | 22 % | 16 to 28 % |
| 1.5 x RAM | 24 (23 complete) | 169.3 ms | 135.3 ms | 21 % | 16 to 26 % |

Processor energy for the whole run (RAPL package counter, laptop idle otherwise): 17.8 % less at 1.1 x and
14.2 % less at 1.5 x. The one-sided 95 % bounds are 13.3 % and 5.2 % less, so more energy is ruled out here.

- An earlier clean session gave 26 % (23 to 30) at 1.1 x and an inconclusive 14 % (-6 to 23) at 1.5 x.
- The guest ran out of memory and killed the program in 2 of the 36 runs at 1.5 x with zswap on, and in none
  of 36 with it off.
- A test inside a cgroup with a memory limit is misleading here: zswap's pool counts against the limit and
  zram's does not.

## Not measured

Real applications, a run on battery, and swap on a disk. zswap can help in front of a disk; Rime does not
set one up.
