# nix/ci: what `.github/workflows/nix.yml` runs

`run-checks.sh` is every command the workflow runs, so a local run is the same command. In the `rime-nix`
container (the host has no Nix):

```
cd /work/<worktree>
nix/ci/run-checks.sh plan /work/scratch/plan        # prints WILL RUN / SKIPPED <check>: <reason>
nix/ci/run-checks.sh build rimed /work/scratch/res  # one check
nix/ci/run-checks.sh build-group /work/scratch/res rimed shell   # several in one store, as one matrix leg runs them
nix/ci/run-checks.sh summary /work/scratch/plan /work/scratch/res
nix/ci/eval-each.sh path:.                        # evaluate every output, one process each
nix/ci/eval-each.sh --shards 5 path:.             # which shard evaluates which output, and each one's estimate
RIME_EVAL_PART=/work/scratch/parts/eval-3 nix/ci/eval-each.sh --shard 3/5 path:.   # one shard, as one eval leg runs it
RIME_EVAL_OUT=/work/scratch/drvs.tsv nix/ci/eval-each.sh --merge /work/scratch/parts path:.   # the plan job's merge
bash nix/ci/test-groups.sh                        # the warm groups with a stub nix (checks.ci runs it)
bash nix/ci/test-eval-shard.sh                    # the shards and the merge with a stub nix (checks.ci runs it)
RIME_FLAKE_CHECKS_FILE=/work/scratch/plan/checks.txt tests/check-suites-run-in-ci.sh
```

(The container has no awk; run these under `nix shell nixpkgs#gawk nixpkgs#gnugrep nixpkgs#gnused nixpkgs#coreutils`.
A GitHub runner has them.)

## Day to day

**Read a run.** Open the run's summary page. The table has one row per check: `pass` or `fail` with its seconds, `REUSED`
with the run it passed in, or `SKIPPED` with the reason. A red "Checks NN" job holds several checks; the row, or the log
group with the check's name, says which one failed. A red "Evaluate shard" means an expression does not evaluate, and its log
has a `FAIL <output>` line with the error; no check ran. From a terminal: `nix/ci/ci-timings.py run ID`. A job's waiting time
is from its creation to its start. Count that apart from its run time: on a busy day it is the larger part.

**What is selected by itself.** Every output is evaluated in every run. A check is built unless it passed this week with
exactly the same inputs, on `main` or earlier in the same pull request. So a text change builds a few checks, and a change
to rimed or nixpkgs builds most of them. Nobody lists files or picks checks. PR validation does select its jobs by the files
changed (`Select tests`), and a change to its own workflow runs them all.

**Get more reuse.** Only a run that finished saves its results. Pushing again to a pull request cancels its running one, so
push once with everything in it.

**Run everything again.** Put the trailer `Rime-CI: fresh` in the head commit's message, or use Run workflow with `fresh`
ticked, or push a branch named `nix/fresh-*`. For one check that you suspect of being flaky, run it locally with
`run-checks.sh build`, or `nix build path:.#checks.x86_64-linux.NAME --rebuild`.

**Add a check.** Add it to `nix/tests/default.nix` (the phone's: `nix/mobile/tests/default.nix`). It runs in the next push; there
is no list to add it to. Without a line in `check-cost.tsv` it counts as an average check until somebody refreshes the
table: download the `result-*` artifacts of a full run, then `cihelp.py cost-table check-cost.tsv DIR... > new.tsv`. A stale
table makes groups uneven and never drops a check.

**Add a slow build.** Needed by many checks: a line in `prebuild.txt`, and the packages job builds it once. Needed by one
check and changing only with nixpkgs or a patch: a line in `slow-builds.txt`, and the job of that check keeps it. An output
that takes over 4 GB to evaluate: a line in `eval-heavy.txt` (the log warns). Outputs that evaluate the same systems: a
line in `eval-together.txt`.

**Leave a check out.** A line with the reason in `checks-not-in-ci.txt` (the phone's: `checks-not-in-ci-arm.txt`). It shows as
`SKIPPED` in every summary.

**Turn a piece off.** Each can be undone alone, without touching a check: empty `eval-together.txt` for one evaluator per output,
empty `slow-builds.txt` for no private caches, `RIME_GROUP_TARGET` in the workflow for smaller groups, and the `fresh`
trailer for no reuse. If a group's evaluation runs out of memory, set `RIME_EVAL_GROUP_GC: "10"` in the shard's `env`.

## How it works

- **Which checks run.** Every flake check except the ones in `checks-not-in-ci.txt`, which carries one line per
  skipped check with its reason. A new check runs in CI the day it lands. A skip entry naming a check that does not
  exist, or with no reason, fails both `plan` and `tests/check-suites-run-in-ci.sh`.
- **What is skipped today.** The five checks that build the Rime kernel (`vm-boot`, `kernel-gate`, `kernel-vm`,
  `kernel-boot-budget`, `kernel-sign`): there is no Rime binary cache yet (TODO(handover) R2), and a kernel build on a 4-vCPU hosted
  runner does not fit the hour.
- **The summary.** The last job lists every flake check as RAN (pass/fail, seconds), REUSED (passed earlier on the
  same inputs, with the run) or SKIPPED (reason) in the run summary, and fails unless every planned check passed or
  was reused and the plan and packages jobs succeeded. Below it, "where each leg's time went" (the metrics table).
- **Warm groups.** The `check` matrix ("Checks NN") has one leg per GROUP of checks, not per check. `plan` packs the
  checks that run (`cihelp.py group`) into at most 24 groups of about 20 min by `check-cost.tsv`: longest first, a check
  preferably beside others of its family (they fetch the same packages). It refuses a packing whose checks are not exactly
  the planned ones. `build-group` builds a group's checks one after another in one store. Each has its own log group,
  result, metrics and kept pass, one that fails does not stop the next, and one the time ran out for is recorded as
  `timeout`. The leg is red if any did not pass, and the summary counts per check as before. A stale cost line only skews the
  balance; refresh with `cihelp.py cost-table`. Tests and mutants: `test-groups.sh`.
- **The phone's checks.** `nix-mobile.yml` runs `checks.aarch64-linux` with the same script on ARM runners: one plan job
  that evaluates them, warm groups by `check-cost-arm.tsv`, a results cache of its own (`rime-check-results-arm-v1-`),
  a summary that gates on every check. No ARM check is skipped. The phone's system holds a dozen packages nobody
  serves, so nearly every check lands in one group.
- **Evaluated once.** The shards also upload the derivations of the checks they evaluated (`drvs-K`), a leg imports them
  and builds `DRV^*`. When a derivation is not there, the leg evaluates the flake attribute, to the same derivation. The
  output it built must be the one the plan evaluated (`results-merge` refuses another).
- **Slow private builds.** `slow-builds.txt` names long builds only one check needs. The leg that runs that check keeps
  them in a cache of their own (`rime-slow-v1-<hash of their drvPaths>`), all or none.
- **Evaluation in shards.** The `eval` matrix ("Evaluate shard N") runs `eval-each.sh --shard K/N` with
  N = `strategy.job-total`; each shard uploads its part (`eval-K`: the items it enumerated, the ones it was given,
  OK/FAIL per item, `attribute<TAB>drvPath<TAB>outPath`). The plan job ("Evaluate and plan") runs `--merge`, which
  refuses unless every output was evaluated exactly once and OK, whatever the shards' exit status said, then `plan`.
  Which shard gets which output is a pure function of the output list and N; `eval-cost.tsv` (hosted seconds per
  item, refresh it from the shards' `OK` lines) only balances them, an item it lacks gets 45 s. The heavy items in
  `eval-heavy.txt` still run alone in their shard, except the ones a line of `eval-together.txt` names: they evaluate
  the same systems, so one evaluator does them all and each keeps its own value and status. `check-eval-shards.py` refuses a nix.yml in which
  a failed shard could leave the plan, a check leg or the summary green. Measured and modelled times: `docs/nixos/ci.md`
  "Evaluation in shards".
- **The checks of this machinery** are `ci` and `ci-userns` (`nix/tests/ci.nix`): the plan, the summary,
  check-suites and the rimed test report against mutants that must be refused, the evaluation shards
  (`test-eval-shard.sh`), actionlint, ci/runner/check-workflows.py,
  the dev cache and check reuse (below) with a stub nix, `check-cache-isolation.py`, the warm groups (`test-groups.sh`), and bubblewrap's user namespace
  inside the build sandbox.
- **Not CI: the development VM.** `nix/dev/dev-vm` (`nix run path:.#dev-vm`) is a persistent VM to try changes in
  (`docs/nixos/dev-vm.md`). It gates nothing; CI runs only `checks.dev-vm`, which tests the script without a VM.

## Dev cache and reuse: build once, reuse everywhere

Every leg used to start from an empty store and compile what cache.nixos.org does not serve: rimed (with its cargo
test, ~25 min) in 45 legs, the desktop's overridden xwayland / speech-dispatcher / plymouth / NetworkManager-openconnect
in 22, COSMIC's patched initial setup (~35 min) in 2. Measured: `artifacts/ci-accel/` (baseline logs, dry-runs of
all 83 checks).

- **Dev cache.** `prebuild.txt` lists those derivations (`NAME ATTRIBUTE [PNAME]`; the attribute must give the SAME
  drvPath the checks build: overrides are reached through a check's own node). The packages job runs
  `prebuild-plan` (key `rime-dev-pkgs-v1-<hash of every item's drvPath>`), restores the Actions cache under that key
  (or the newest older one), `prebuild` (an item the cache holds is REUSED: substituted, not built again, and the
  report says which run built it; the others BUILT; only the outputs the plan names are realised, never `DRV^*`),
  `prebuild-report`, and on a miss
  `dev-cache-export`: the items' runtime closures, ONLY the paths no cache.nixos.org key signed, as a zstd
  `file://` binary cache (`cihelp.py export`: narinfos may name references the cache does not hold; Nix fetches those
  from cache.nixos.org). Measured: a few hundred MB. Every leg restores it (exact key, else the newest) and builds
  with `--option extra-substituters file://…?trusted=1`: unsigned, so `trusted=1`, which Nix accepts only from a
  trusted user (install-nix-action makes `runner` one; the packages job prints `trusted-users`). Nix still checks
  every NAR against its narinfo hash. There is no global `require-sigs = false`.
- **Results cache (check reuse).** A leg whose check passed runs `export-result` (refuses anything but `pass`): the
  output path's narinfo (no NAR: nothing reads the outputs, and they came to 500 MB a run) and a manifest line `check outPath run sha date`. The summary job's `results-merge`
  adds only checks whose result in this run is `pass` (and whose output is the one the plan evaluated), drops a prior
  pass whose check failed now on the same inputs, and saves `rime-check-results-v1-<ISO week>-<run>-<attempt>`. The
  plan job restores the newest of this week's, merges the shards' drvPaths and output paths (`RIME_EVAL_OUT`), and `plan`
  (`RIME_CHECK_DRVS`, `RIME_RESULTS`) takes a check out of the matrix when the manifest names the output path it just
  evaluated AND `nix path-info --store file://<results cache> <outPath>` finds it: same output path = same derivation
  = same inputs. Never decided from a log or a time. The summary row is `REUSED | PASSED EARLIER, same inputs, run N`,
  never `pass`. A new ISO week starts empty (every check runs at least once a week).
- **Fresh run (reuse nothing).** A branch named `nix/fresh-*`, the trailer `Rime-CI: fresh` in the head commit's
  message (a trailer, not prose), or Run workflow with `fresh` ticked. The plan still records prior passes, so a
  fresh FAILURE of a check that passed on the same inputs says `flake signal: ... PASSED in run N`. The packages job
  then skips the dev cache restore too (rimed and its third-party crates compile again).
- **rimed: deps, compile, test.** `rimed.deps` (nix/pkgs/rimed.nix, nix/pkgs/rimed-deps.py) compiles the workspace's
  third-party crates from the Cargo.toml files and Cargo.lock alone (every member an empty body), so it changes only
  with a manifest or the lock; rimed copies its target directory and compiles only the 13 members (its build log
  says `rimed-deps: N third-party units reused, M compiled here`; M is 0 when deps matches). rimed itself is only
  compiled; its cargo test is the `rimed-cargo-test` check (`rimed.cargoTest`: the same derivation with checkPhase
  on), which gates the run through the summary and which nix-release's checks-rimed job builds before anything is published.
- **Scope.** A push restores caches of its own branch and of the default branch (main, which has none of these); a
  `pull_request` run also restores its base branch's (feat/nixos). So the first run of a new `nix/*` branch is cold
  and a PR to feat/nixos starts from feat/nixos's caches. A PR's saves stay in its merge ref (`refs/pull/N/merge`):
  a fork cannot write a cache another run reads, and the workflow keeps `contents: read`, no secrets, no
  `actions: read` (nothing queries the caches API).
- **Budget.** The repository's Actions cache is capped at 10 GB (3.9 GB used by cargo caches before this). One dev
  cache per prebuild key (a rimed or nixpkgs change makes a new one; older ones age out after 7 days unused) and one
  small results cache per run.
- **Never in a release.** `check-cache-isolation.py` (run by `checks.ci`, with mutants) fails if nix-release.yml,
  nix-kernel-sign.yml or build-image.yml names either cache, `trusted=1`, unsigned-path options, or caches a Nix path
  in the Actions cache (build-image's cargo cache is fine).
- **Metrics.** `run-checks.sh build` time-stamps its log and writes `CHECK.metrics.json` (`cihelp.py metrics`):
  eval seconds, paths substituted (and how many from the dev cache), local builds with the three longest, whether it
  compiled rimed, the VM test's own time, the dev cache state (exact / fallback / none). The summary job tables them
  (`cihelp.py metrics-table`) and uploads them as the `metrics` artifact.
- **Timings across runs.** `ci-timings.py` (stdlib + `gh api`): `workflows` (per workflow median / p90 wall, success,
  runner-minutes, queue times, per-job and per-step totals) and `run ID` (one run, with its metrics artifact).

## integrate/: what an integrator runs locally

`nix/ci/integrate/` holds the helpers every integration used to copy into `artifacts/integrate-wave<N>/`. Each one
works on the checkout it lives in (RIME_TREE overrides):

- `drive.sh TAG P check...` (in the container): evaluates each check's drvPath, then builds them P at a time; logs
  and `summary.txt` in `/work/artifacts/<checkout name>/TAG/` (RIME_ART), builds in RIME_BUILD_DIR. A check whose
  output was already valid in the store before its build is `REUSED` (it passed earlier on the same inputs; nothing
  ran), not `PASS`.
- `outs.sh` (in the container): every check's outPath and whether it is BUILT, MISSING or EVALFAIL.
- `kat-run.sh` (on the host): `hostlayer-katana` on katana's real sanitised snapshot; the snapshot's digest is printed
  before and after, and nothing from it is committed.
