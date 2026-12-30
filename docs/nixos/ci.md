# Nix CI on GitHub-hosted runners

`.github/workflows/nix.yml` on `ubuntu-24.04` hosted runners (4 vCPU, 16 GB, an empty Nix store every job, no Rime
binary cache yet, R2). Jobs: **eval** (eight "Evaluate shard N" runners, each evaluating its share of the flake outputs
one per process with `nix/ci/eval-each.sh --shard K/N`), **plan** ("Evaluate and plan": merge the shards, refusing
anything less than every output evaluated exactly once and OK, then pick the checks, leaving out the ones that PASSED
EARLIER on the same inputs), **packages** (what many legs would
each compile, `nix/ci/prebuild.txt`: rimed's third-party crates, rimed (compiled; its cargo test is the
`rimed-cargo-test` check), Rime's other packages, the desktop's and
COSMIC's overrides, built ONCE and kept as the dev cache), at most 24 **check** legs ("Checks NN", each a warm group of
checks: `nix/ci/run-checks.sh build-group`, substituting from the dev cache), and **summary** (every check RAN, REUSED or SKIPPED; the metrics table;
the results cache). How the two caches work and their limits: `nix/ci/README.md` "Dev cache and reuse"; measured
before/after: "Build once, reuse everywhere (11-04)" below.

## Measured (11-02)

Per-job wall time, from the GitHub API (`completed_at - started_at`), of the last two full runs on `feat/nixos`:

| Job | run 41400977973 (b46d4b46d) | run 41450212626 (aa86b8883) |
|---|---|---|
| Evaluate and plan | 670 s | 606 s |
| Packages | 1407 s | 1084 s |
| slowest check | terminal-look 3211 s | terminal-look 2371 s |
| next slowest | security 2369, update-e2e 2256, update-client 1972 | desktop 1865 (failed, see below), security 1792, polish 1791 |
| median check leg | about 1100 s | 1044 s |

A check leg is mostly setup and download: a VM check that takes 2-5 min on katana takes 20-30 min on the runner.

## Build once, reuse everywhere (11-04)

Before (run 41732071922, 82 legs, cancelled at 95.7 min): 1,347 runner-minutes, 39 jobs waited > 1 min for a runner
(max 22.5: the hosted concurrent-job limit), rimed compiled in 45 legs (15-40 min each), COSMIC's initial setup in 2
(~35 min), the desktop overrides in 22. After: see the three measured runs below (`nix/ci/ci-timings.py run ID`;
evidence `/var/lab/rime-nix/artifacts/ci-accel/`).

Dev cache size measured from the rime-nix store (11-04): the 12 items' unsigned runtime closure is 16 paths, 337 MB
of NAR, 177 MB zstd with cosmic-initial-setup's `-debug` output (133 MB NAR), which the export now leaves out.

## Evaluation in shards (11-22)

Before: one "Evaluate and plan" runner evaluated all 131 outputs, 1500-1517 s every run (two weeks of runs, constant),
and every check leg waited for it: a PR whose 93 checks were all REUSED still took 26 min. The work, per attribute,
from three hosted plan logs (runs 44968969858, 44975989375, 44990757301; median per attribute, now
`nix/ci/eval-cost.tsv`): 3,785 evaluator-seconds, of which the 8 heavy items (`eval-heavy.txt`, 7-12.5 GB each, run
alone) are 709 s and the 123 light ones (<= 4.3 GB, 4 at a time) ~3,080 s. Checks are 3,466 s of it; packages and
configurations only ~260 s, so leaving them out of the gate would save ~4 % and is not done: a broken expression
anywhere still stops the run before any leg starts.

Now: a matrix of 8 shards. `eval-each.sh --shard K/N` assigns items greedily, longest first, to the least loaded
shard, weighting a heavy item 4x (it runs alone), so a shard's estimate is Σ heavy + Σ light / 4: 186 s for each of
the 8 (`eval-each.sh --shards 8 path:.`; 248 s for 6; 1,511 s for 1 shard, against the 1,500 s measured, so the model
holds for the single runner). Replaying the hosted per-item times through the shard's own scheduler (lights in
listing order, 4 at a time) gives a worst shard of 218 s for 8 (270 s for 6). Starting the lights longest first would
make that 199 s, but it starts a shard's biggest light evaluators together: their peaks sum to ~14.9 GB in one shard,
against ~12.2 GB in listing order and ~14.7 GB on the single runner before, so it is not done. 8, not
6, for margin: one runner's per-item times varied by up to ~50 % between two runs of the same tree (L16 below). Membership is a pure function of the flake's outputs and N (`strategy.job-total`, the matrix's own
size): the cost table only moves the balance. Memory per runner is unchanged (the same 4-at-a-time gate and heavy
items alone). The plan job downloads the 8 parts and `eval-each.sh --merge` refuses a missing or duplicated part, a
part from another revision, an output no shard or two shards evaluated, and an output without its drvPath and output
path; each shard resolves its output paths itself, since the plan runner never instantiates the derivations.
`nix/ci/check-eval-shards.py` (checks.ci, with mutants) refuses a nix.yml where a failed shard could let the plan,
a check leg or the summary pass. Expected gate: ~220 s of evaluation + ~35 s setup and listing per shard, then
~1 min for the plan job: about 5 min instead of 26 (modelled; the first CI run measures it).

Measured on the L16 (16 threads, 29 GB, Nix 2.34.9, `RIME_EVAL_JOBS=4`, `--option eval-cache false`, same tree,
2026-11-22; ~0.68x the hosted per-item time, so these show the mechanism, not the hosted minutes): one unsharded run
1,026 s; 6 shards one after another 184-261 s each; 8 shards 136-196 s each (evaluation 127-183 s). Both merges were byte-identical to the
unsharded `drvs.tsv`. Peak memory of one evaluator per shard 4.2-12.0 GB (the heavy items), lights <= ~3.4 GB.

Why not `nix-eval-jobs` or Nix's evaluation cache: every runner starts cold (the eval cache would need to be carried
between runs, keyed by the flake's hash, so it helps only a re-run of the same revision), and the cost is dominated by
single ~12 GB, ~100 s evaluations that neither can split.

## One walk of the release systems (12-29)

By December the longest shard took 500 s and the outputs 3,577 s of runner time (heavy items plus a quarter of the light
ones). Four of them, `rime-release-plan`, `rime-release-toplevels`, `release-plan` and `release-unit`, each evaluated all
48 release systems, 378 to 500 s apiece, for the same facts. `nix/release/default.nix` now reads those facts once
(`facts`), and `eval-each.sh` gives the four to one evaluator (`nix/ci/eval-together.txt`): 433, 521 and 509 s on hosted
runners, for all four. That leaves about 2,300 s, which five shards do as soon as eight.

Memory of that evaluator on the 16 GB runner: 9.8, 9.4 and 10.7 GB, with 4.2 GB free at the least. A machine with more
memory and cores shows more (12.7 to 17.2 GB on one with 62 GB). Above 12 GB `eval-each.sh` warns.
`RIME_EVAL_GROUP_GC=10` brings it to 6.7 to 7.8 GB and costs about 90 s. When one of the four is broken, the group says
where it was, that item is evaluated alone and named, and the rest go again together: 17 min in all, under the shard's 25.

What sets the longest shard now is that group and `release-licences` (407 to 492 s), which evaluates the 48 systems with
another configuration.

## Warm groups (12-29)

Before (Nix run 52432584789, a full run of a PR: 115 legs, one check each): 102 min from push to the summary, 874
runner-minutes. The longest path was the slowest evaluation shard (14 min), the plan (1), a wait for a runner (27) and
`mobile-control` (60). Where the legs' 45,128 build seconds went, from their metrics: 13,060 s in the VM tests. The rest was
each leg fetching up to 4.2 GB (11.4 GB unpacked), evaluating its check again (33 s for a desktop, 427 to 524 s for the
release checks) and compiling what its neighbours compiled too (rime-buds in 54 legs, 131 s each). All repositories of
the account share 40 hosted jobs, so 115 legs also made every other workflow wait: PR validation takes 6 to 9 min on free
runners and 39 min at the median (64 runs since 12-22).

Now: one store per group of checks. What a group shares is fetched and built once; the evaluation shards hand over their
derivations; rime-buds is in the dev cache; `mobile-control` (2,900 s of patched phone packages) and `terminal-look` (1,182 s
of a Hyprland variant) keep their private builds in a cache of their own. `nix/tests/kernel-sign.nix` no longer evaluates
its four systems for every other check: looking up any check cost 17 s and 1.7 GB of a hosted runner before its own work.

After (the change's own run, 52590045386): the 88 checks that both runs built took 634 runner-minutes as single legs and
340 in groups, a figure that includes five checks more, so at least 46 % less. The two runs' totals, 874 and 398, do not
compare: the first built 115 checks and the second 93. The longest group ran 26 min. From push to the summary took more
than 111 min all the same, because the jobs waited a median 22 min for a runner; the gain in time to green is not shown yet.

Why not batch the light evaluations too: measured on a hosted runner, one check took 25 CPU seconds, four in one process
61 and eight 90, but at 4.5 and 7.8 GB, so fewer of them fit beside each other and four runs of one were as fast.

## The phone's checks in groups (12-29)

`nix-mobile.yml` ran each of the 17 ARM checks on a runner of its own, and eight of them compiled the same phone packages
(Mesa, Rime's Roblox, the portal, Pure Maps): 252 runner-minutes, the longest leg 52 min (run 52561619633). In two groups the
same 17 checks took 58 (longest 30 min, run 52612274394) and 83 (longest 54 min, run 52626406279), both with every cache
empty: in the first group nine checks after `mobile-boot` needed under two minutes each. The phone's slowest packages are kept
in a cache of their own from then on, and a check that passed with the same inputs is reused, as in nix.yml.

Why 58 and 83: not the caches and not the work. Both runs built the same 444 derivations for `mobile-boot` and fetched the
same 2,068 paths; the second group took 28 and 27 min. The first group's runner was slower in the second run: Mesa 1,416 s
against 843, Rime's Roblox 1,133 against 672, 1.45 times as long at the median of the 17 packages that took over 30 s, and the VM
reached the same point of its boot after 343 s against 161. The phone's session then also restarted 24 times, against none.
`mobile-boot` took 3,008 s against 1,601: 552 s of the difference is before its VM started, 855 s in it. Why that runner was
slower is not known; the logs name no CPU.

## PR validation: the engine jobs stay apart (12-29)

Putting the ten "Package engine" jobs on four runners and the three installer jobs on one was worked out and rejected. Replayed on
the recorded waits of the 41 pull request runs since 12-22 that ran them, the test stage ends at 21.0 min (median) as it is. Packed, it ends at
22.6 min if the jobs get random places in the queue and at 17.7 if they always get the earliest. For that, suites would share
installed packages, `$HOME` and kernel settings, and one could pass because of another.

Its `image` job builds `mobile-stage1`, `mobile-images` and `mobile-kernel-config-fresh` on x86, which `nix.yml` also runs.
`nix.yml` evaluates nothing while the PC's kernel image has no signature, so a nixpkgs update that broke the phone's
ramdisk went in unseen.

## Timeouts (11-02, from these figures)

Each limit is at least twice the slowest measurement, so a slow day passes and a hang is still stopped long before
GitHub's 6 h:

| Limit | before | now | slowest seen |
|---|---|---|---|
| plan job (one runner evaluating everything) | 45 min | 25 min | 11.2 min; 25.3 min by 11-22, so it went back to 45 |
| eval shard / plan job (11-22, the shards) | | 25 / 15 min | modelled ~4 min per shard, ~1 min plan |
| packages job | 150 min | 50 min | 23.5 min |
| `RIME_CHECK_TIMEOUT` (the build, recorded as TIMED OUT with its time) | 9900 s | 6600 s | 3211 s |
| check step / check job | 170 / 180 min | 115 / 125 min | 53.5 min |

The step limit stays above `RIME_CHECK_TIMEOUT` plus run-checks.sh's 60 s kill grace, so a check that runs too long
is recorded, not cut off. If a leg ever passes 55 min, raise these from the new measurement rather than guessing.

## Failures seen on the hosted runner, and what was done

| Check | Run | What happened | Now |
|---|---|---|---|
| keymap-luks | both | the passphrase was typed before plymouth held the question; plymouth has no type-ahead, every key was lost, the test waited 300 s | fixed (nix/hygiene): see "keymap-luks under load" |
| hostgates-net | 41400977973 | H2 asked NetworkManager to connect 0.3 s after hostapd started, while wpa_supplicant was restarting (nixpkgs restarts it when a radio appears): "No suitable device found". Passed in 41450212626: a race | fixed (nix/hygiene): the test waits for the device's state (managed, past `unavailable`) and for a scan that saw the SSID; mutant `hostgates-net.mutants.wifi-no-wait` |
| hostgates-disks | 41400977973 | not the VM: rimed's relay test `two_desktops_cannot_hold_one_rendezvous`, compiled in the same leg | fixed by aa86b8883 (the relay claims a room before it sends the 101); passed in 41450212626 (1618 s) |
| release-unit | 41400977973 | the release dry-run proof met the new `nix/ci/eval-each.sh` | fixed by 8bc447255; passed in 41450212626 (218 s) |
| desktop | 41450212626 | the guest wrote nothing after `register-nix-paths` at 11.9 s; 287 s later the driver gave up: "Shell did not start in time". Passed in every earlier run | fixed (nix/ci2): plymouthd stopped answering; see "desktop: a splash that stops answering". The module bounds the splash's units and stops plymouthd; `checks.desktop-plymouth-stuck` (mutants `no-kill`, `no-bound`) |
| any | (earlier runs) | a substitute download from cache.nixos.org failed mid-build | `run-checks.sh` retries a build once when the log says a download failed, never on a builder failure (`nix/ci/fixtures/`, checks.ci) |

## desktop: a splash that stops answering

Hosted job 125298150203 (run 41450212626; log `/var/lab/rime-nix/artifacts/ci2/desktop-41450212626.log`): after
switch-root, `Starting Tell Plymouth To Write Out Runtime Data...` at 10.6 s (plymouth-read-write.service,
`Before=sysinit.target`, no timeout of its own) and then nothing: no sysinit.target, so no test backdoor, and the
driver gave up 287 s later. Six local runs of the same check, pinned to 2 CPUs with 4 and 6 busy loops, all passed
(`desktop-pinned-{a,b}-{1,2,3}.log`): not reproduced by load. Freezing plymouthd (SIGSTOP) just before
plymouth-read-write gives the hosted console log line for line, ending at "Reached target Remote File Systems", rc 1
(`desktop-experiment-freeze-plymouthd.log`). Why plymouthd stopped answering on the runner is not known; what it
cost is: plymouth-quit-wait has `TimeoutSec=0` and greetd starts after it, so on a machine the same fault holds the
greeter forever.

Fix (`nix/modules/desktop.nix`, "Boot splash"): plymouth-read-write and plymouth-quit are bounded to 15 s and
plymouth-quit-wait to 60 s; when one of them does not finish, its `ExecStopPost` SIGKILLs plymouthd by its pid file
(a stopped process ignores SIGTERM; a pid whose `comm` is not plymouthd is left alone) and logs `rime: plymouthd (pid N)
did not answer <unit>` to the kernel log. `checks.desktop-plymouth-stuck` freezes plymouthd before plymouth-read-write:

| Run | Result | Log (`/var/lab/rime-nix/artifacts/ci2/`) |
|---|---|---|
| the check | PASS: plymouth-read-write timed out at 24.0 s, plymouthd killed, sysinit.target at 24.1 s, rime-greet on VT 1; test script 28.7 s | `plymouth-stuck.log` |
| mutant `no-bound` (the units as plymouth ships them) | FAILS with the hosted runner's error: "Shell did not start in time" | `plymouth-stuck-mut-no-bound.log` |
| mutant `no-kill` (bounded, plymouthd left frozen) | FAILS: both units time out, then systemctl loses PID 1 ("Transport endpoint is not connected") and multi-user.target is never seen | `plymouth-stuck-mut-no-kill.log` |
| `checks.desktop` with the fix | PASS (test script 45.6 s) | `desktop-ci2.log` |
| `checks.desktop` with the fix, pinned to 2 CPUs with 4 busy loops, 3 times | PASS 3/3 (50-57 s); no `rime: plymouthd` line, so the bounds never fired on a slow but answering splash | `desktop-fix-pinned-{1,2,3}.log` |
| the check, pinned the same way, twice | PASS 2/2 (sysinit.target at 27.9 s and 27.3 s) | `plymouth-stuck-pinned-{1,2}.log` |

## keymap-luks under load

What the hosted runner showed (job 125136131267): the initrd asked for the passphrase at 4.3 s, the test typed at
4.9 s, plymouth started at 5.45 s and its agent at 5.61 s. Plymouth drops keys that arrive before it holds a
question, so nothing was typed into the prompt that existed.

The check now types only when the guest says the keys will be read: the ask report waits for the keymap load to
finish **and** for plymouth's own trace (`plymouth.debug=stream:/run/rime-test-plymouth.trace`, read in the initrd)
to show it queued the n-th password request, then prints `agent=plymouth`; the test refuses to type otherwise.

Proof that this holds when the machine is short of CPU, on katana: the test driver and QEMU pinned with `taskset` to
2 host CPUs, with 4 busy loops pinned to the same 2 CPUs (load ~12):

| Run | Result | Log (`/var/lab/rime-nix/artifacts/hygiene/`) |
|---|---|---|
| fixed check, twice | PASS both (75 s, 76 s): every ask reported `agent=plymouth`, gb and ch unlock at the first ask, the us control refuses | `keymap-luks-pinned-1.log`, `keymap-luks-pinned-2.log` |
| mutant `type-early` (no wait: the check before 11-02) | FAILS in 28 s: "the gb passphrase was refused" | `keymap-luks-mutant-type-early-pinned.log` |
| fixed check, unpinned | PASS | `keymap-luks.log` |

The runner is `nix/tests/lib/run-pinned.sh DRIVER LOG CPUS HOGS` (inside the rime-nix container, where /dev/kvm
is): it builds nothing, it runs a built test driver (the check's `driver` attribute, `bin/nixos-test-driver`) under
`taskset`.
The same method is how to check any VM test for timing races before trusting it on the runner.

## hostgates-net under load

Same method, same 2 CPUs and 4 busy loops (katana's own load was ~28 at the time, other builds running):

| Run | Result | Log (`/var/lab/rime-nix/artifacts/hygiene/`) |
|---|---|---|
| mutant `wifi-no-wait` (asks NetworkManager to connect as soon as hostapd runs: the check before 11-02) | FAILS in 56 s with the hosted runner's error: "No suitable device found for this connection" | `hostgates-net-mutant-wifi-no-wait-pinned.log` |
| fixed check, twice | PASS both (95 s, 116 s): H2 (both profiles), H3 (WireGuard, OpenVPN), shares, rpcbind | `hostgates-net-pinned-1.log`, `hostgates-net-pinned-2.log` |
| fixed check, unpinned | PASS (test script 110 s) | `hostgates-net.log` |

Re-run in verification (11-03, logs in `/var/lab/rime-nix/artifacts/verify-hygiene/`): the mutant is a race, so it does not
fail every time. Pinned to CPUs 4,5 with 4 busy loops it PASSED (a new run, not the failing log of the same name above); with 6
it failed in `wifi_ap` because `nmcli -s -g 802-11-wireless-security.psk` read back an EMPTY psk while wpa_supplicant
restarted, and hostapd refused a 0-length passphrase (`-pinned-2.log`); on CPU 4 alone with 6 it failed with "No suitable
device found" (`-pinned-3.log`). These mutant runs were at the content before the psk wait below. The empty-psk read is a race the fixed check had too: `wifi_up` now waits until the psk
reads back non-empty. With that, the fixed check PASSES pinned to CPUs 4,5 (110 s) and to CPU 4 alone (134 s), 6 busy
loops each (`hostgates-net-final-pinned-45.log`, `hostgates-net-final-pinned-4.log`).

Two traps found while making it, both in the test, not the product:

- The test driver's shell runs with `pipefail`: `for i in ...; do [ ... ] && basename $i; done | grep .` fails whenever
  the LAST item does not match, even though an earlier one printed. Look a file up with `grep -l` instead.
- A NetworkManager VPN is based on the primary connection, and NetworkManager routes the VPN server's address through
  that device's gateway. In a NixOS VM test the primary connection is QEMU's user network (eth0), so a server on the
  test VLAN (eth1) gets the handshake through eth1 and every data packet sent out of eth0: activated, no traffic.
  Base the VPN on the VLAN's device: `nmcli connection up <vpn> ifname eth1`.

**The mutant made deterministic (nix/ci2, 11-03).** A race mutant proves nothing when it passes. `hostgates-net` now
holds wpa_supplicant down for 20 s right before the wait (`wifi_hold_supplicant` in hostlayer-common.nix: the unit
stopped, its D-Bus activation refused by a runtime `ConditionPathExists=!/run/rime-test-wpa-hold` drop-in, a
`systemd-run --on-active=20s` timer lifts it): the Wi-Fi device is `unavailable`, as it is while nixpkgs restarts
wpa_supplicant for a new radio, on every run, not only on a slow runner. The check waits it out (24.4 s, NetworkManager
"re-acquiring supplicant interface", then "Started WPA Supplicant instance") and passes; the mutant `wifi-no-wait`
(no wait, no autoconnect, `nmcli connection up` at once) fails with the hosted error "No suitable device found for this
connection" (`/var/lab/rime-nix/artifacts/ci2/hostgates-net2.log`, `hostgates-net2-mut-wifi-no-wait.log`). Pinned to 2 CPUs with 4 busy loops: the check
PASSES and the mutant FAILS the same way (`hostgates-net-pinned.log`, `hostgates-net-mut-wifi-no-wait-pinned.log`).
Only `hostgates-net` sets the hold; `hostlayer-katana` (run by hand) does not.
