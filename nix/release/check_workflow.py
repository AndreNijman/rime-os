#!/usr/bin/env python3
"""The security shape of the Nix release workflows (docs/nixos/updates-and-release.md §15.3, §6.4, §7).

  check_workflow.py WORKFLOW.yml [...]

Refuses, for every workflow given:
  - a `uses:` that is not a local ./ path or pinned by a 40-character commit SHA;
  - a `run:` script containing ${{ inputs.* }} or ${{ github.event.* }} (inputs reach scripts only through env:);
  - a job with `id-token: write` (a signer: the client cannot tell signers apart) that is not on a GitHub-hosted
    runner, not restricted to refs/heads/main, or not in the nix-release environment;
  - a job calling nix-kernel-sign.yml (the kernel's MOK signer) that is not restricted to refs/heads/main: off main
    the release is a dry run, and the feat/nixos signing proof is a dispatch of nix-kernel-sign.yml itself.
    "Restricted" is exact for both rules (main_only): the if: is a conjunction with the term
    github.ref == 'refs/heads/main' itself, never a substring of an || or a negation;
  - a self-hosted job that lacks the fork-PR guard, or names the nix-release environment, RIME_NIX_CACHE_KEY,
    RIME_CACHE_TOKEN or the R2 secrets;
  - any job outside the nix-release environment naming those secrets (RIME_BRIDGE_PAYLOAD_KEY too), or naming them
    without being restricted to refs/heads/main;
  - for nix-release.yml, an oras push (the bridge payload) before rime-bridge-payload-release signed the payload
    against files/system/trust/nixos-bridge-payload.pub, or with no --verify of the pulled-back copy after it;
  - pull_request_target, a workflow-level permission grant, the stand-in's test-only switches (--test-signing,
    --allow-test-variants, RIME_TEST_BEFORE_PUSH) and the VM tests' fast stage (--test-stage-level: a release stages
    at zstd level 19, delta.md §8);
  - for nix-release.yml, a publish without its older-source guard: no --os-history "$GITHUB_WORKSPACE" or
    --shell-history, a checkout that is not full history, --allow-older-source other than from the rollback input,
    or a rollback that is not refused on a re-run (github.run_attempt other than 1: a re-run keeps its inputs);
  - for nix-release.yml, a publish job with no free-disk check (df, exit 1) before its artifact download;
  - for nix-release.yml, a deltas step that does not fail the job on exit 3 (a broken merged stage);
  - for nix-release.yml, a concurrency that, evaluated for every trigger, ref and action, lets a push or the daily pickup on
    main cancel or overtake a running release (release_kept_problems, concurrency_problems: they share one group, and
    only the newest waits), serializes a dispatch on main, the daily refresh or a verify as a whole (each is in a group of its own run),
    or does not cancel a dry run off main for the next push there, or that does not serialize the jobs
    (job_concurrency_problems): every job in the nix-release environment in ONE writer group (the payload in its
    own), never cancelled, queue: max (GitHub's default queue cancels a waiting job for the next); every build job in
    a group of its own action, ref, job and matrix key, cancel-in-progress except for a push or the schedule on main,
    with !cancelled() and never always();
  - for nix-release.yml, a build job that may enter its group before the run knows whether it is
    superseded (superseded_gate: one fail-open `rime-nix-release superseded` step, last in an input job, and every
    such job needing it with the top-level term needs.<job>.outputs.superseded != 'true'), and a job that builds or
    checks without waiting for the nothing-to-release job, or that it stops other than by its SUCCESSFUL answer 'true'
    on a release (unchanged_gate, the if: evaluated for every result, answer and action: a failed, cancelled or skipped check releases);
  - for nix-release.yml, a release that leaves the class 2 catalogue out: no `closure --catalogue-out`, no build of
    .#rime-release-catalogue, or no run of checks.release-plan;
  - for nix-release.yml, a variant matrix that is not exactly the flake's variant set: a matrix other than
    MATRIX_FROM_FLAKE, fail-fast not false, max-parallel other than LEGS_AT_ONCE, no job evaluating VARIANT_NAMES and
    VARIANT_LEGS, a variant name written in the workflow (outside comments), or a publish that can run without a job that merged every leg and ran `check-stage`;
  - for nix-release.yml, release checks that can be left out (release_checks): the flake not evaluated in one matrix
    of shards [1..N] by `eval-each.sh --shard ${{ matrix.shard }}/${{ strategy.job-total }}`, the shards not merged
    (`eval-each.sh --merge`) by a job that needs them, release-unit, release-plan or rimed-cargo-test not built in an
    unconditional step, or a check-stage job that does not need each of those jobs with result == 'success';
  - for nix-release.yml, a job building a release closure whose Nix does not trust Rime's cache through the cache gate
    (nix/release/cache_gate.py, §6.3 step 1): an unconditional `cache_gate.py ensure` step before the Nix install,
    extra-substituters "$RIME_CACHE_GATE" (a http://127.0.0.1:PORT URL in env:), fallback = false, >= 12 download
    attempts, the $CACHE_URL reachability check; and, in every job whose Nix trusts the gate, a nix build /
    nix-store --realise / nix-build / nix shell / nix run / nix develop not run under
    `cache_gate.py retry --ensure --` (which makes the gate answer before each try: Nix BUILDS what a substituter it
    cannot reach holds);
  - for nix-release.yml (plan_and_payload_sources), a job that publishes without evaluating rime-release-plan itself
    before it publishes, or that downloads the base job's nix-release-plan-* artifact; a job building the bridge
    payload that realises $top without first checking it is plain's toplevel (`-nixos-system-rime-plain-[0-9]`).
  - for nix-release.yml (uploads_overwrite), an upload-artifact step without overwrite: true (a rerun of a failed job
    uploads under the name its first attempt used, and would be refused).
  - for nix-release.yml (downloads_uploaded), a download-artifact step whose name (or pattern) no upload-artifact step
    in a job it needs, directly or through another, can produce: the download fails, and only when that job runs.
Exit status 1 with one line per finding.
"""

import re
import sys

import yaml

SHA_PIN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
SECRETS = ("RIME_NIX_CACHE_KEY", "RIME_CACHE_TOKEN", "RIME_R2_ACCESS_KEY_ID", "RIME_R2_SECRET_ACCESS_KEY",
           "RIME_R2_ENDPOINT", "RIME_BRIDGE_PAYLOAD_KEY")
# The bridge payload's release signer, and the trusted key line it must match (docs/nixos/bridge.md).
PAYLOAD_RELEASE = "rime-bridge-payload-release"
PAYLOAD_PUB = "files/system/trust/nixos-bridge-payload.pub"
PUSH_RE = re.compile(r"oras\"?\s+push\b")
# a test key, a test configuration (rime-vm's test account), a shell hook from the environment and a stage below
# level 19 (update-e2e's; `stage` takes no abbreviation of it, so the full name is the only spelling)
# The listing `rime-nix-release unchanged` gets: this workflow's runs on main, per status, every status not completed.
UNCHANGED_FIELDS = "{id, status, display_title}"  # the title tells a refresh, which cannot publish a release
UNCHANGED_LISTING = 'actions/workflows/nix-release.yml/runs?branch=main&status=$st&per_page=100'
TEST_ONLY = ("--test-signing", "--allow-test-variants", "RIME_TEST_BEFORE_PUSH", "--test-stage-level")
FORK_GUARD = "github.event.pull_request.head.repo.full_name == github.repository"
ROLLBACK_LINE = 'if [ "$ROLLBACK" = true ]; then rb=(--allow-older-source); fi'
# A re-run keeps the dispatch's inputs: a rollback re-run after a newer release would move edge back again.
ROLLBACK_ONCE = 'if [ "$ROLLBACK" = true ] && [ "$RUN_ATTEMPT" != 1 ]; then '
# Concurrency (concurrency_problems, job_concurrency_problems). A run-level group is of its run or of its ref, and
# never one a job is in; the jobs that write for the release share WRITER_GROUP (the payload: PAYLOAD_GROUP).
RUN_GROUP_PREFIXES = ("nix-release-run-", "nix-release-build-")
WRITER_GROUP = "nix-release-publish"
PAYLOAD_GROUP = "nix-release-payload"
INPUT_JOBS = ("changes", "variants")
RUN_IDS = ("101", "102")
CONCURRENCY_REFS = ("refs/heads/main", "refs/heads/feat/nixos", "refs/heads/feat/other")
# The two daily runs, by the text of their cron (github.event.schedule): the refresh of the channel document, which
# builds nothing and never waits for a release, and the rime-shell pickup, a release like a push's.
REFRESH_CRON, PICKUP_CRON = "23 2 * * *", "53 2 * * *"
# (event, action); a scheduled run's action comes from its cron, never from an input (run_context).
CONCURRENCY_RUNS = (("push", None), ("schedule", "release"), ("schedule", "refresh"), ("workflow_dispatch", "release"),
                    ("workflow_dispatch", "verify"), ("workflow_dispatch", "refresh"),
                    ("workflow_dispatch", "promote"))
# The variant matrix comes from the flake (nix/release/variants.nix) and from nowhere else.
VARIANT_NAMES = ".#legacyPackages.x86_64-linux.rime-release.names"
VARIANT_LEGS = ".#legacyPackages.x86_64-linux.rime-release.legs"  # which variants each leg builds (nix/release/legs.nix)
MATRIX_FROM_FLAKE = "${{ fromJSON(needs.variants.outputs.matrix) }}"
# Hosted jobs the account runs at once (GitHub Pro: 40), shared by the release matrix and every PR's checks.
HOSTED_CONCURRENCY = 40
# The release legs at once (the variant matrix's max-parallel): 32, so main's 32 desktop/feature sets build in one
# wave (the 48 with the anti-cheat twins in two), and slots left for the run's own check jobs and PR validation
# (OTHER_SLOTS).
LEGS_AT_ONCE = 32
OTHER_SLOTS = 8
assert LEGS_AT_ONCE + OTHER_SLOTS <= HOSTED_CONCURRENCY
VARIANT_LITERAL_RE = re.compile(r"\bplain-[a-z]")
# The release checks (release_checks): the flake evaluated in a matrix of shards and merged, and each check built.
EVAL_EACH = "nix/ci/eval-each.sh"
SHARD_ARG = "--shard ${{ matrix.shard }}/${{ strategy.job-total }}"
MERGE_IF = "needs.changes.outputs.build == 'full'"
RELEASE_CHECKS = ("release-unit", "release-plan", "rimed-cargo-test")


MAIN_ONLY = "github.ref == 'refs/heads/main'"
# gh_expr evaluates these job-status functions from the context ("cancelled()": False, ...).
STATUS_FUNCTIONS = ("always", "cancelled", "success", "failure")

_EXPR_TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|(&&|\|\||==|!=|!|\(|\)|,)|([A-Za-z_][A-Za-z0-9_.-]*))")


def gh_expr(text, ctx):
    """The value of a GitHub expression (`${{ ... }}`, or a plain value) under `ctx` ({"github.ref": ..., ...}). The
    subset the workflow's concurrency and if: conditions use: string literals, context names, == != (case-insensitive,
    as GitHub compares strings), ! && || with GitHub's short-circuit values, parentheses, format() and the status
    functions (their values from ctx, e.g. ctx["cancelled()"]). Anything else raises."""
    if not isinstance(text, str):
        return text
    m = re.fullmatch(r"\s*\$\{\{(.*)\}\}\s*", text, re.S)
    if not m:
        return text
    toks, pos, src = [], 0, m.group(1)
    while pos < len(src):
        t = _EXPR_TOKEN.match(src, pos)
        if not t or t.end() == pos:
            if src[pos:].strip() == "":
                break
            raise ValueError(f"unsupported expression at {src[pos:]!r}")
        pos = t.end()
        if t.group(1):
            toks.append(("str", t.group(1)[1:-1].replace("''", "'")))
        elif t.group(2):
            toks.append(("op", t.group(2)))
        elif t.group(3):
            toks.append(("name", t.group(3)))
    i = 0

    def peek():
        return toks[i] if i < len(toks) else (None, None)

    def take(kind=None, val=None):
        nonlocal i
        k, v = peek()
        if (kind and k != kind) or (val and v != val):
            raise ValueError(f"expected {val or kind} at token {i} of {src!r}")
        i += 1
        return v

    truthy = lambda v: v not in (None, False, 0, "")

    def primary():
        k, v = peek()
        if k == "str":
            return take()
        if (k, v) == ("op", "("):
            take()
            x = or_()
            take("op", ")")
            return x
        if (k, v) == ("op", "!"):
            take()
            return not truthy(primary())
        if k == "name":
            take()
            if v in ("true", "false"):
                return v == "true"
            if peek() == ("op", "("):
                if v in STATUS_FUNCTIONS:
                    take()
                    take("op", ")")
                    if f"{v}()" not in ctx:
                        raise ValueError(f"unknown context {v}()")
                    return ctx[f"{v}()"]
                if v != "format":
                    raise ValueError(f"unsupported function {v}")
                take()
                args = [or_()]
                while peek() == ("op", ","):
                    take()
                    args.append(or_())
                take("op", ")")
                return re.sub(r"\{(\d+)\}", lambda g: str(args[1 + int(g.group(1))] or ""), args[0])
            if v not in ctx:
                raise ValueError(f"unknown context {v}")
            return ctx[v]
        raise ValueError(f"unexpected token {v!r} in {src!r}")

    def cmp_():
        x = primary()
        while peek() in (("op", "=="), ("op", "!=")):
            op = take()
            y = primary()
            same = (str(x).lower() if x is not None else None) == (str(y).lower() if y is not None else None)
            x = same if op == "==" else not same
        return x

    def and_():
        x = cmp_()
        while peek() == ("op", "&&"):
            take()
            y = cmp_()
            x = y if truthy(x) else x
        return x

    def or_():
        x = and_()
        while peek() == ("op", "||"):
            take()
            y = and_()
            x = x if truthy(x) else y
        return x

    out = or_()
    if i != len(toks):
        raise ValueError(f"trailing tokens in {src!r}")
    return out


def _truthy(v):
    return v not in (None, False, 0, "", "false")


def run_context(event, action, **more):
    """What a run's expressions see: inputs only on a dispatch, github.event.schedule only on a scheduled run."""
    return {"github.event_name": event, "inputs.action": action if event == "workflow_dispatch" else None,
            "github.event.schedule": {"release": PICKUP_CRON, "refresh": REFRESH_CRON}[action]
            if event == "schedule" else None, **more}


def schedule_problems(wf):
    """The daily refresh and the daily pickup are two crons: the refresh re-signs the channel document while a release
    runs, and the pickup waits for that release. The `changes` job turns the refresh's cron into action refresh (which
    builds nothing), and the job that refreshes runs for that action on main and no other."""
    on, jobs, bad = wf.get("on", wf.get(True)) or {}, wf.get("jobs") or {}, []
    crons = [e.get("cron") for e in (on.get("schedule") or [])]
    if crons != [REFRESH_CRON, PICKUP_CRON]:
        bad.append(f"schedule: the crons must be {REFRESH_CRON!r} (refresh) and {PICKUP_CRON!r} (pickup), not {crons}")
    what = next((st for st in (jobs.get("changes") or {}).get("steps") or [] if st.get("id") == "what"), {})
    line = f'[ "$SCHEDULE" = "{REFRESH_CRON}" ] && action=refresh'
    if (what.get("env") or {}).get("SCHEDULE") != "${{ github.event.schedule }}" \
            or line not in [ln.strip() for ln in str(what.get("run", "")).splitlines()]:
        bad.append(f"schedule: the changes job must hold `{line}`, SCHEDULE from github.event.schedule")
    signers = [j for j in jobs.values() if any(re.search(r'"\$tool" refresh\b', str(st.get("run", "")))
                                               for st in j.get("steps") or [])]
    if len(signers) != 1:
        return bad + [f"schedule: one job must refresh the channel document, not {len(signers)}"]
    for ref in CONCURRENCY_REFS:
        for action in ("release", "verify", "refresh", "promote"):
            for event in ("push", "schedule", "workflow_dispatch"):
                ctx = {"github.ref": ref, "github.event_name": event, "needs.changes.outputs.action": action}
                try:
                    runs = _truthy(gh_expr("${{ " + _bare(str(signers[0].get("if", ""))) + " }}", ctx))
                except ValueError as e:
                    return bad + [f"schedule: the refresh job's if: {e}"]
                if runs != (ref == "refs/heads/main" and action == "refresh"):
                    bad.append(f"schedule: on {ref}, {event}, action {action}, the refresh job "
                               f"{'runs' if runs else 'does not run'}")
    return bad


def concurrency_problems(c):
    """What is wrong with nix-release.yml's RUN-level concurrency block `c`, evaluated for every trigger, ref and
    action. The pushes and the daily pickup on main share ONE group, never cancelled, GitHub's default queue: a release that
    has started ends, and only the newest later one waits. A dispatch on main, the daily refresh and a verify on any
    ref are never serialized as a whole: each is in a group of its own run. Off main, a push is a dry-run proof in a group of its
    ref, cancelled by the next push there."""
    bad = []
    groups, releases = {}, set()
    for ref in CONCURRENCY_REFS:
        for event, action in CONCURRENCY_RUNS:
            vals = []
            for run_id in RUN_IDS:
                ctx = run_context(event, action, **{"github.ref": ref, "github.run_id": run_id})
                try:
                    vals.append((gh_expr(c.get("group"), ctx), _truthy(gh_expr(c.get("cancel-in-progress"), ctx))))
                except ValueError as e:
                    return [f"concurrency: {e}"]
            (group, cancel), (group2, _) = vals
            run = f"{event}{'/' + action if action else ''} on {ref}"
            if not isinstance(group, str) or not group.startswith(RUN_GROUP_PREFIXES):
                bad.append(f"concurrency: {run} is in group {group!r}, outside {RUN_GROUP_PREFIXES}: a run-level group "
                           "may not be a job's (publish's, payload's or a build's)")
            if ref == "refs/heads/main" and event != "workflow_dispatch" and action != "refresh":
                if group != group2:
                    bad.append(f"concurrency: {run} is in a group of its own run: two releases would build at once")
                if cancel:
                    bad.append(f"concurrency: {run} cancels the release that is running")
                if c.get("queue", "single") != "single":
                    bad.append("concurrency: only the newest push waits for a running release (no queue: at run level)")
                releases.add(group)
            elif ref == "refs/heads/main" or action == "verify":
                if group == group2:
                    bad.append(f"concurrency: {run} is in group {group!r} for every run: a dispatch on main, the "
                               "daily refresh or a verify is never serialized as a whole (it starts at once)")
                if cancel:
                    bad.append(f"concurrency: {run} is cancelled as a whole; only its build jobs may be")
            else:
                if group != group2:
                    bad.append(f"concurrency: {run}: a dry run's group must be its ref's, not its run's")
                if not cancel:
                    bad.append(f"concurrency: {run} is a superseded dry run and must cancel")
                groups.setdefault(group, set()).add(ref)
    if len(releases) > 1:
        bad.append(f"concurrency: a push and the daily pickup on main are in different groups ({sorted(releases)})")
    for g, refs in groups.items():
        if len(refs) > 1:
            bad.append(f"concurrency: group {g!r} is shared by {sorted(refs)}; a dry run gets a group of its own ref")
    return bad


def _job_group(job, ctx):
    c = job.get("concurrency")
    if c is None:
        return None, None, None
    if isinstance(c, str):
        return gh_expr(c, ctx), False, None
    return gh_expr(c.get("group"), ctx), _truthy(gh_expr(c.get("cancel-in-progress"), ctx)), c.get("queue")


def release_kept_problems(wf):
    """A release that runs on main, played against what GitHub does when another run arrives (docs: "Control the
    concurrency of workflows and jobs"): a run or job entering a group that is in use cancels the holder when its own
    cancel-in-progress is true; otherwise it waits, and takes the place of one already waiting unless queue: max. Run
    101 has every job of its own running when 102 and then 103 arrive, each of them a push or the daily pickup: nothing of
    101 may be cancelled, 102 must give way to 103, and 103 must wait. A dispatched release that runs when a push
    arrives keeps its jobs too."""
    top, jobs, bad = wf.get("concurrency") or {}, wf.get("jobs") or {}, []

    def ctx(event, run_id):
        return run_context(event, "release", **{"github.ref": "refs/heads/main", "github.run_id": run_id})

    def enters(event, run_id):
        c = ctx(event, run_id)
        return gh_expr(top.get("group"), c), _truthy(gh_expr(top.get("cancel-in-progress"), c))

    def killed(first, second):
        """The jobs of the running `first` that `second`'s jobs cancel, when both runs are under way."""
        out = []
        for name, job in jobs.items():
            for mk in _matrix_keys(job):
                g1, _, _ = _job_group(job, {**ctx(*first), **mk})
                g2, cancel, _ = _job_group(job, {**ctx(*second), **mk})
                if g1 is not None and g1 == g2 and cancel:
                    out.append(name)
        return sorted(set(out))
    try:
        for e1 in ("push", "schedule"):
            for e2 in ("push", "schedule"):
                (g1, _), (g2, cancel) = enters(e1, "101"), enters(e2, "102")
                if g1 != g2:
                    bad.append(f"a {e2} (102) does not wait for the {e1} release that runs (101)")
                    if killed((e1, "101"), (e2, "102")):
                        bad.append(f"a {e2} (102) cancels jobs of the running {e1} release (101): "
                                   f"{', '.join(killed((e1, '101'), (e2, '102')))}")
                elif cancel:
                    bad.append(f"a {e2} (102) cancels the running {e1} release (101)")
                elif enters("push", "103")[0] != g2 or top.get("queue") == "max":
                    bad.append(f"a {e2} (102) that waits is not replaced by the next push (103)")
        for e in ("push", "schedule"):
            hit = killed(("workflow_dispatch", "101"), (e, "102"))
            if hit:
                bad.append(f"a {e} (102) cancels jobs of a dispatched release that runs (101): {', '.join(hit)}")
    except ValueError as e:
        return [f"concurrency: {e}"]
    return [f"release kept: {b}" for b in dict.fromkeys(bad)]


def _matrix_keys(job):
    """The matrix contexts a job's concurrency group may name, each with two values to tell instances apart."""
    m = (job.get("strategy") or {}).get("matrix")
    if m is None:
        return [{}]
    if isinstance(m, dict) and set(m) == {"shard"}:
        return [{"matrix.shard": 1}, {"matrix.shard": 2}]
    # a release leg (nix/release/legs.nix): keyed by its first variant, building one or two
    return [{"matrix.leg": "plain", "matrix.variants": "plain plain-virtualization",
             "matrix.title": "plain + plain-virtualization"},
            {"matrix.leg": "plain-gaming", "matrix.variants": "plain-gaming plain-gaming-virtualization",
             "matrix.title": "plain-gaming + plain-gaming-virtualization"}]


def job_concurrency_problems(jobs):
    """The JOB-level layer of nix-release.yml's concurrency (the run-level one is concurrency_problems):
      - every job in the nix-release environment (it writes the cache, the channel document, a channel or the bridge
        payload) is in WRITER_GROUP, or PAYLOAD_GROUP for the job that pushes the payload, with cancel-in-progress
        false and queue: max. Never cancelled mid-write, and a waiting writer is never replaced by the next (GitHub's
        default queue keeps one pending job per group and cancels it);
      - every other job except the two that only resolve inputs (changes, variants) is a build: its group is
        cancel-in-progress except for a push or the schedule on main (whose job never cancels a release's), of its own action (a verify never cancels a release's job), ref, job and matrix key, and
        never a writer's. Its if: uses !cancelled(), never always(): a job whose if: is always() keeps running when
        it is cancelled."""
    bad = []
    seen = {}
    for name, job in jobs.items():
        env = job.get("environment")
        env = env.get("name") if isinstance(env, dict) else env
        payload = any(PAYLOAD_RELEASE in str(st.get("run", "")) for st in (job.get("steps") or []))
        found = []
        for ref in CONCURRENCY_REFS:
            for event, action in CONCURRENCY_RUNS:
                for mk in _matrix_keys(job):
                    ctx = run_context(event, action, **{"github.ref": ref, **mk})
                    try:
                        group, cancel, queue = _job_group(job, ctx)
                    except ValueError as e:
                        return [f"job {name}: concurrency: {e}"]
                    if env == "nix-release":
                        want = PAYLOAD_GROUP if payload else WRITER_GROUP
                        if group != want or cancel or queue != "max":
                            found.append(f"job {name}: writes for the release, so its concurrency must be group "
                                         f"{want}, cancel-in-progress false, queue: max (group {group!r}, cancel "
                                         f"{cancel}, queue {queue!r})")
                    elif name not in INPUT_JOBS:
                        merge = ref == "refs/heads/main" and event != "workflow_dispatch"
                        if not isinstance(group, str) or cancel == merge or queue is not None:
                            found.append(f"job {name}: a build job must be in a group of its own action, ref, job and "
                                         "matrix key, cancel-in-progress except for a push or the schedule on main")
                        elif group in (WRITER_GROUP, PAYLOAD_GROUP) or group.startswith(RUN_GROUP_PREFIXES):
                            found.append(f"job {name}: a build job may not be in a writer's or a run's group "
                                         f"({group})")
                        else:
                            kind = "verify" if action == "verify" else "release"
                            seen.setdefault(group, set()).add((name, tuple(sorted(mk.items())), ref, kind))
        bad += list(dict.fromkeys(found))
        if env != "nix-release" and name not in INPUT_JOBS:
            terms = [_bare(t) for t in _top_level(_bare(str(job.get("if", ""))), "&&")]
            if "always()" in terms:
                bad.append(f"job {name}: a cancellable build job's if: must use !cancelled(), not always() (a job whose "
                           "if: is always() is not cancelled)")
    for g, who in seen.items():
        if len({(n, mk) for n, mk, _, _ in who}) > 1:
            bad.append(f"job concurrency group {g!r} is shared by {sorted({n for n, _, _, _ in who})}: a build job's "
                       "group is of its own job and matrix key")
        if len({ref for _, _, ref, _ in who}) > 1:
            bad.append(f"job concurrency group {g!r} spans refs {sorted({r for _, _, r, _ in who})}")
        if len({kind for _, _, _, kind in who}) > 1:
            bad.append(f"job concurrency group {g!r} is shared by a verify and a release: a verify would cancel a "
                       "release's build")
    return bad


def _top_level(expr, sep):
    """Split an expression on `sep` outside parentheses and quotes."""
    parts, depth, quote, cur, i = [], 0, None, "", 0
    while i < len(expr):
        ch = expr[i]
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote, cur = ch, cur + ch
        elif ch == "(":
            depth, cur = depth + 1, cur + ch
        elif ch == ")":
            depth, cur = depth - 1, cur + ch
        elif depth == 0 and expr.startswith(sep, i):
            parts.append(cur)
            cur, i = "", i + len(sep)
            continue
        else:
            cur += ch
        i += 1
    parts.append(cur)
    return parts


def _bare(expr):
    """Whitespace collapsed, the ${{ }} wrapper and redundant outer parentheses removed."""
    e = " ".join(str(expr).split())
    m = re.fullmatch(r"\$\{\{(.*)\}\}", e)
    e = m.group(1).strip() if m else e
    while e.startswith("(") and e.endswith(")") and _balanced(e[1:-1]):
        e = e[1:-1].strip()
    return e


def _balanced(expr):
    depth, quote = 0, None
    for ch in expr:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and quote is None


def main_only(cond):
    """True only when the if: is a conjunction (no top-level ||) one of whose terms is exactly MAIN_ONLY: then the job
    cannot run on any other ref, whatever the other terms say. A substring would accept `MAIN_ONLY || true`,
    `!(MAIN_ONLY)` or `github.ref == 'refs/heads/main-x'`."""
    e = _bare(cond)
    if not e or not _balanced(e) or len(_top_level(e, "||")) != 1:
        return False
    return any(_is_main_term(_bare(t)) for t in _top_level(e, "&&"))


# The same comparison written without spaces or with the operands swapped (GitHub expressions take single-quoted
# strings only). Decision (wave 4 integration): these are the same restriction, so refusing them was a false refusal;
# the match is still exact, so `refs/heads/main-x` or a negation never passes.
_MAIN_TERM_RE = re.compile(r"github\.ref\s*==\s*'refs/heads/main'|'refs/heads/main'\s*==\s*github\.ref")


def _is_main_term(term):
    return _MAIN_TERM_RE.fullmatch(term) is not None


def hosted(runs_on):
    labels = runs_on if isinstance(runs_on, list) else [runs_on]
    labels = [str(x) for x in labels]
    return "self-hosted" not in labels and all(re.match(r"^(ubuntu|windows|macos)-[0-9a-z.]+$", x) for x in labels)


def payload_order(steps):
    """A job that pushes with oras pushes the bridge payload: only after rime-bridge-payload-release signed it against
    the trusted key line (which also ran the bridge's verify_payload), and it checks the pulled-back copy with --verify
    after the push."""
    runs = [str(s.get("run", "")) for s in steps]
    push = [i for i, r in enumerate(runs) if PUSH_RE.search(r)]
    if not push:
        return []
    bad = []
    signed = [i for i, r in enumerate(runs)
              if any(PAYLOAD_RELEASE in ln and PAYLOAD_PUB in ln and "--verify" not in ln for ln in r.splitlines())]
    if not signed or min(signed) >= push[0]:
        bad.append(f"the payload is pushed before {PAYLOAD_RELEASE} signs it against {PAYLOAD_PUB}")
    after = "\n".join(runs[push[0]:])
    after = after[PUSH_RE.search(after).end():]
    if not re.search(re.escape(PAYLOAD_RELEASE) + r"\"?\s+--verify\s+" + re.escape(PAYLOAD_PUB), after):
        bad.append(f"the pushed payload is not checked with {PAYLOAD_RELEASE} --verify after the push")
    return bad


# What builds rimed or a variant from source: a variant's toplevel (the matrix leg), what the variants share (the base
# job: rimed among it), every toplevel at once, and the bridge payload's closure.
RELEASE_BUILDS = (".#legacyPackages.x86_64-linux.rime-release.toplevel.", ".#legacyPackages.x86_64-linux.rime-release.base",
                  "rime_release_shared",
                  ".#rime-release-toplevels", ".#rime-bridge-payload-closure")


def _release_builds(runs):
    return [i for i, r in enumerate(runs)
            if any("nix build" in ln and "--dry-run" not in ln and any(b in ln for b in RELEASE_BUILDS)
                   for ln in r.splitlines())]


def _logical_lines(run):
    """A run: script's commands: comment lines dropped, backslash continuations joined."""
    out, cur = [], ""
    for ln in str(run).splitlines():
        s = ln.strip()
        if not cur and (not s or s.startswith("#")):
            continue
        if s.endswith("\\"):
            cur += s[:-1] + " "
            continue
        out.append(cur + s)
        cur = ""
    if cur:
        out.append(cur)
    return out


_SUBST = "extra-substituters = %s\\n"
_ATTEMPTS_RE = re.compile(r"download-attempts = (\d+)\\n")
_PREFLIGHT_RE = re.compile(r'curl -fsS( --retry \d+)? "\$CACHE_URL/nix-cache-info"( >/dev/null)?')


GATE_ENSURE = "python3 nix/release/cache_gate.py ensure"
GATE_RETRY = "python3 nix/release/cache_gate.py retry --ensure -- "
GATE_URL_RE = re.compile(r"http://127\.0\.0\.1:\d{2,5}")
# Nix commands that may substitute (or build what they cannot substitute). nix eval / flake metadata only evaluate.
NIX_SUBSTITUTES_RE = re.compile(r"(?:^|[\s;&|(`])(?:nix (?:build|shell|run|develop)|nix-store (?:--realise|-r)|nix-build)\b")


def _unconditional(step):
    return "if" not in step and not step.get("continue-on-error")


def _starts_gate(step):
    """The step runs `cache_gate.py ensure` as a command of its own (not `|| true`, not behind if:)."""
    return _unconditional(step) and any(ln == GATE_ENSURE for ln in _logical_lines(step.get("run", "")))


def _installs_rime_cache(steps, i):
    """Step i installs Nix trusting Rime's cache through the gate at the cache's own priority (behind cache.nixos.org,
    as on a machine: no ?priority= override), with fallback off and at least 12 download attempts, and fails when the
    cache cannot be reached."""
    if "if" in steps[i] or steps[i].get("continue-on-error"):
        return False
    lines = _logical_lines(steps[i].get("run", ""))
    inst = [n for n, ln in enumerate(lines) if "/install --daemon" in ln and "--nix-extra-conf-file" in ln]
    for n in inst:
        ln = lines[n]
        tries = _ATTEMPTS_RE.search(ln)
        if not (_SUBST in ln and "extra-trusted-public-keys = %s\\n" in ln and tries and int(tries.group(1)) >= 12
                and "fallback = false\\n" in ln
                and ln.find("extra-substituters") < ln.find("extra-trusted-public-keys")
                and ln.rstrip().endswith("' \"$RIME_CACHE_GATE\" \"$RIME_CACHE_PUBKEY\")")):
            continue
        if any(_PREFLIGHT_RE.fullmatch(later) for later in lines[n + 1:]):
            return True
    return False

def substitutes_published(steps):
    """A job that builds a release closure substitutes from cache.rimeos.com from its Nix install on (§6.3 step 1).
    The cache holds one narHash per path forever; a path rebuilt non-reproducibly instead is refused at publish
    ("published already with another content"). The second main release rebuilt steam-run's fhsenv rootfs and was
    refused there (2026-11-06): the cache was added only after the toplevels were built."""
    runs = [str(s.get("run", "")) for s in steps]
    builds = _release_builds(runs)
    if not builds:
        return []
    gate = [i for i in range(len(steps)) if _starts_gate(steps[i])]
    ok = [i for i in range(len(steps)) if _installs_rime_cache(steps, i) and any(g < i for g in gate)]
    if not ok or min(ok) >= builds[0]:
        return ["builds a release closure without substituting from Rime's cache through the gate first (unconditional "
                f"steps before it: `{GATE_ENSURE}`, then the Nix installer's --nix-extra-conf-file sets "
                "extra-substituters $RIME_CACHE_GATE (no ?priority= override), extra-trusted-public-keys "
                "$RIME_CACHE_PUBKEY, fallback = false and download-attempts >= 12, then curl -fsS "
                "\"$CACHE_URL/nix-cache-info\" checks the cache answers)"]
    return []


PLAN_BUILD_RE = re.compile(r"\bnix build\b.*\.#rime-release-plan\b")
PAYLOAD_TOPLEVEL_CHECK = '[[ "$top" =~ ^/nix/store/[0-9a-z]{32}-nixos-system-rime-plain-[0-9] ]]'


def downloads_uploaded(jobs):
    """Every artifact a nix-release.yml job downloads is uploaded by a job it needs (directly or transitively). The
    names are compared as written, `${{ }}` expressions included; a `pattern:` matches with fnmatch. A merge that
    drops an upload step leaves the download looking for an artifact no run makes, and nothing fails until assemble."""
    import fnmatch

    def needs(j):
        n = (jobs.get(j) or {}).get("needs") or []
        return [n] if isinstance(n, str) else list(n)

    def upstream(j):
        seen, todo = set(), needs(j)
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo += needs(n)
        return seen

    def uploads(j):
        return {str((st.get("with") or {}).get("name"))
                for st in ((jobs.get(j) or {}).get("steps") or []) if "actions/upload-artifact@" in str(st.get("uses", ""))}

    bad = []
    for j, job in jobs.items():
        made = set().union(*[uploads(u) for u in upstream(j)])
        for st in (job or {}).get("steps") or []:
            if "actions/download-artifact@" not in str(st.get("uses", "")):
                continue
            w = st.get("with") or {}
            if "name" in w and str(w["name"]) not in made:
                bad.append(f"jobs.{j}: downloads artifact {w['name']!r}, which no job it needs uploads")
            elif "pattern" in w and not any(fnmatch.fnmatchcase(m, str(w["pattern"])) for m in made):
                bad.append(f"jobs.{j}: downloads pattern {w['pattern']!r}, which no upload of a job it needs matches")
    return bad


def uploads_overwrite(steps):
    """Every artifact upload in nix-release.yml replaces an artifact of the same name: a rerun of a failed job
    (`gh run rerun --failed`) uploads again under the name its first attempt used, and upload-artifact v4 refuses an
    existing name unless overwrite is true, so the rerun would die at its last step."""
    return [f"upload-artifact step {st.get('with', {}).get('name', '?')!r} must set overwrite: true (a rerun of the "
            "job uploads under the same name)"
            for st in steps if "actions/upload-artifact@" in str(st.get("uses", ""))
            and (st.get("with") or {}).get("overwrite") is not True]


def plan_and_payload_sources(steps):
    """A job that publishes evaluates the plan itself, from its checkout, before it publishes, and downloads no plan an
    earlier job wrote (the base job's nix-release-plan-* artifact is for assemble's check-stage only): the checks that
    gate the channel never rest on a file a job without secrets produced. A job that builds the bridge payload realises
    a toplevel that is plain's (the store name carries the variant, then its version) and nothing else."""
    bad = []
    runs = [str(s.get("run", "")) for s in steps]
    publish = [i for i, r in enumerate(runs) if re.search(r'rime-nix-release"? publish\b', r)]
    if publish:
        plan = [i for i, r in enumerate(runs) if any(PLAN_BUILD_RE.search(ln) for ln in _logical_lines(r))]
        if not plan or min(plan) >= publish[0]:
            bad.append("publishes without evaluating rime-release-plan from its own checkout first")
        for s in steps:
            w = s.get("with") or {}
            if "download-artifact" in str(s.get("uses", "")) and \
                    "nix-release-plan" in str(w.get("name", "")) + str(w.get("pattern", "")):
                bad.append("a job that publishes downloads a plan an earlier job wrote")
    build = [i for i, r in enumerate(runs) if "rime-bridge-payload-build" in r]
    if build:
        realise = [i for i, r in enumerate(runs) if 'nix-store --realise "$top"' in r]
        text = "\n".join(runs[realise[0]].splitlines()) if realise else ""
        if not realise or PAYLOAD_TOPLEVEL_CHECK not in text \
                or text.index(PAYLOAD_TOPLEVEL_CHECK) > text.index('nix-store --realise "$top"'):
            bad.append(f"builds the payload without checking, before the realise, that $top is plain's toplevel "
                       f"({PAYLOAD_TOPLEVEL_CHECK})")
    return bad


def _trusts_gate(steps):
    return any("/install --daemon" in ln and "$RIME_CACHE_GATE" in ln
               for s in steps for ln in _logical_lines(s.get("run", "")))


def gate_wrapped(steps):
    """In a job whose Nix trusts the gate, every Nix command that may substitute runs under `cache_gate.py retry
    --ensure --`: the gate answers before each try (Nix skips a substituter it cannot reach and BUILDS its paths:
    measured with Nix 2.35), and a failure on a transient error of Rime's cache (Pages answering 429 or 5xx) is run
    again instead of failing the release."""
    if not _trusts_gate(steps):
        return []
    bad = []
    for s in steps:
        for ln in _logical_lines(s.get("run", "")):
            if NIX_SUBSTITUTES_RE.search(ln) and not ln.startswith(GATE_RETRY):
                bad.append(f"runs Nix outside `{GATE_RETRY.strip()}` while trusting the gate: {ln[:120]}")
    return bad


def gate_url(wf, job):
    """RIME_CACHE_GATE, where a job that trusts the gate reads it, is a loopback URL (the gate listens only there)."""
    env = dict(wf.get("env") or {})
    env.update(job.get("env") or {})
    v = str(env.get("RIME_CACHE_GATE", ""))
    return [] if GATE_URL_RE.fullmatch(v) else [f"RIME_CACHE_GATE must be http://127.0.0.1:PORT in env:, not {v!r}"]

def userns_first(steps):
    """A hosted job that may build rimed from source (a release toplevel or the payload closure) lifts Ubuntu 24.04's
    AppArmor user-namespace restriction first: rimed's checkPhase runs bubblewrap inside the Nix sandbox and fails
    with "bwrap: setting up uid map: Permission denied" without it (the first main release, 2026-11-05)."""
    runs = [str(s.get("run", "")) for s in steps]
    builds = _release_builds(runs)
    if not builds:
        return []
    # An unconditional step that runs the sysctl as a command of its own: not a comment, not `|| true`, not behind if:
    # or continue-on-error (each would let the build start under the restriction).
    lifted = [i for i, s in enumerate(steps)
              if "if" not in s and not s.get("continue-on-error")
              and any(re.fullmatch(r"sudo sysctl -w kernel\.apparmor_restrict_unprivileged_userns=0", ln.strip())
                      for ln in runs[i].splitlines())]
    if not lifted or min(lifted) >= builds[0]:
        return ["builds rimed without lifting the user-namespace restriction first "
                "(sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0)"]
    return []


def _result_ok(term, d):
    """needs.<d>.result == 'success', or a parenthesised || of success/skipped comparisons on that same job."""
    t = _bare(term)
    one = rf"needs\.{re.escape(d)}\.result\s*==\s*'(success|skipped)'"
    alts = [_bare(x) for x in _top_level(t, "||")]
    return (all(re.fullmatch(one, a) for a in alts)
            and any(re.fullmatch(rf"needs\.{re.escape(d)}\.result\s*==\s*'success'", a) for a in alts))


def skip_safe(jobs, advisory=()):
    """GitHub gives an if: without a status function an implicit success(), which is false when ANY upstream job was
    skipped, even one a job only reaches through another. kernel-sign is optional (skipped with no signing host), so
    publish and payload were skipped after a green build on the first main release (2026-11-06). A job downstream of
    a job that can be skipped must be a conjunction with a top-level always() or !cancelled() term and, for each job
    it needs, a top-level term requiring that job's result to be success (parsed terms, not substrings: a quoted
    'always()' or a needs.<job>.outputs reference does not count). Except an `advisory` job (the nothing-to-release
    check): its failure must NOT stop the jobs that need it, and matrix_shape evaluates their condition instead."""
    def deps(j):
        n = (jobs.get(j) or {}).get("needs") or []
        return [n] if isinstance(n, str) else list(n)
    bad = []
    for name in jobs:
        seen, todo = set(), deps(name)
        while todo:
            d = todo.pop()
            if d not in seen:
                seen.add(d)
                todo += deps(d)
        if not any("if" in (jobs.get(d) or {}) for d in seen):
            continue
        e = _bare(jobs[name].get("if", ""))
        terms = [_bare(t) for t in _top_level(e, "&&")] if e and _balanced(e) and len(_top_level(e, "||")) == 1 else []
        if not any(t in ("always()", "!cancelled()") for t in terms):
            bad.append(f"job {name}: downstream of a job that can be skipped, its if: needs a top-level always() "
                       "or !cancelled() term")
        for d in deps(name):
            if d in advisory:
                continue
            if not any(_result_ok(t, d) for t in terms):
                bad.append(f"job {name}: with always() its if: must require needs.{d}.result == 'success'")
    return bad


def _needs(job):
    n = (job or {}).get("needs") or []
    return [n] if isinstance(n, str) else list(n)


def _runs_cmd(step, pattern):
    return any(re.search(pattern, ln) for ln in _logical_lines(step.get("run", "")))


def _shard_job(job):
    """A job that evaluates one shard of the flake (eval-each.sh --shard): not a variant leg."""
    return any(_runs_cmd(st, re.escape(EVAL_EACH) + r" --shard\b") for st in (job.get("steps") or []))


def release_checks(jobs):
    """Every flake output is evaluated and every release check is built before anything is assembled
    (docs/nixos/updates-and-release.md §7), in jobs beside the matrix:
      - ONE job evaluates the flake in shards: its matrix is exactly shard: [1..N], its step runs
        `eval-each.sh --shard ${{ matrix.shard }}/${{ strategy.job-total }}` (N is the matrix's own size, so a shard
        added or dropped cannot leave an output to nobody), unconditionally, without continue-on-error;
      - ONE job needs it and merges the parts (`eval-each.sh --merge`, which refuses unless every output was evaluated
        exactly once and OK), in a step with no if: other than MERGE_IF and no continue-on-error;
      - each of RELEASE_CHECKS is built (`nix build ... .#checks.x86_64-linux.<name>`, not a dry run) in an
        unconditional step of a job without continue-on-error;
      - the job that merges every leg and runs check-stage needs every one of those jobs, and its if: has the exact
        top-level term needs.<job>.result == 'success' for each (not success || skipped: a skipped check is not a
        passed one)."""
    bad = []
    shard = [n for n, j in jobs.items() if _shard_job(j)]
    if len(shard) != 1:
        return [f"one job must evaluate the flake in shards ({EVAL_EACH} --shard), not {len(shard)}"]
    sj = jobs[shard[0]]
    m = (sj.get("strategy") or {}).get("matrix")
    shards = m.get("shard") if isinstance(m, dict) and set(m) == {"shard"} else None
    if not isinstance(shards, list) or not shards or shards != list(range(1, len(shards) + 1)):
        bad.append(f"job {shard[0]}: its matrix must be exactly shard: [1..N], not {m!r}")
    steps = [st for st in (sj.get("steps") or []) if _runs_cmd(st, re.escape(EVAL_EACH) + r" --shard\b")]
    for st in steps:
        if not any(re.search(re.escape(EVAL_EACH) + r" " + re.escape(SHARD_ARG) + r"(\s|$)", ln)
                   for ln in _logical_lines(st.get("run", ""))):
            bad.append(f"job {shard[0]}: run {EVAL_EACH} {SHARD_ARG} (N from the matrix, never written in)")
        if not _unconditional(st):
            bad.append(f"job {shard[0]}: its evaluation step is conditional or has continue-on-error")
    if sj.get("continue-on-error"):
        bad.append(f"job {shard[0]}: an evaluation shard may not continue on error")
    merge = [(n, st) for n, j in jobs.items() for st in (j.get("steps") or [])
             if _runs_cmd(st, re.escape(EVAL_EACH) + r" --merge\b")]
    if len(merge) != 1:
        bad.append(f"one step must merge the evaluation shards ({EVAL_EACH} --merge), not {len(merge)}")
        merger = None
    else:
        merger, st = merge[0]
        if shard[0] not in _needs(jobs[merger]):
            bad.append(f"job {merger}: merges the shards without needing {shard[0]}")
        if st.get("continue-on-error") or jobs[merger].get("continue-on-error") \
                or ("if" in st and str(st["if"]).strip() != MERGE_IF):
            bad.append(f"job {merger}: the merge step may only carry if: {MERGE_IF}, and never continue on error")
    checkers = {}
    for name in RELEASE_CHECKS:
        target = f".#checks.x86_64-linux.{name}"
        found = [n for n, j in jobs.items() if not j.get("continue-on-error")
                 for st in (j.get("steps") or []) if _unconditional(st)
                 and any("nix build" in ln and "--dry-run" not in ln and re.search(re.escape(target) + r"(\s|$)", ln)
                         for ln in _logical_lines(st.get("run", "")))]
        if not found:
            bad.append(f"no unconditional step builds {target}")
        checkers[name] = found
    required = {shard[0]} | ({merger} if merger else set()) | {n for f in checkers.values() for n in f}
    assemble = [n for n, j in jobs.items()
                if any(_runs_cmd(st, r'rime-nix-release"? check-stage\b') for st in (j.get("steps") or []))]
    if not assemble:
        bad.append("no job runs check-stage, so nothing waits for the release checks")
    for a in assemble:
        e = _bare(jobs[a].get("if", ""))
        terms = [_bare(t) for t in _top_level(e, "&&")] if e and _balanced(e) and len(_top_level(e, "||")) == 1 else []
        for r in sorted(required):
            if r not in _needs(jobs[a]):
                bad.append(f"job {a}: must need {r} (a release check)")
            if not any(re.fullmatch(rf"needs\.{re.escape(r)}\.result\s*==\s*'success'", t) for t in terms):
                bad.append(f"job {a}: its if: must require needs.{r}.result == 'success'")
    return bad


def unchanged_jobs(jobs):
    """The jobs that run `rime-nix-release unchanged` (nothing to release)."""
    return [n for n, j in jobs.items()
            if any(re.search(r'rime-nix-release"? unchanged\b', ln)
                   for st in (j.get("steps") or []) for ln in _logical_lines(str(st.get("run", ""))))]


UNCHANGED_RESULTS = ("success", "failure", "cancelled", "skipped")


def unchanged_gate(job, u):
    """Problems with a build job's if: against the nothing-to-release job `u`: evaluated (gh_expr) with every other job
    succeeded, on main, a push, not superseded, not released, for each result of `u` x its answer x the action, the
    job must run unless `u` succeeded, answered 'true' and the action is release. A cancelled run is not asked."""
    cond = str(job.get("if", "")).strip()
    if not cond:
        return [f"its if: must stop it only on {u}'s successful answer 'true' (it has no if:)"]
    names = set(re.findall(r"[A-Za-z_][A-Za-z0-9_.-]*", re.sub(r"'(?:[^']|'')*'", "", cond)))
    ctx = {"github.ref": "refs/heads/main", "github.event_name": "push", "github.repository": "o/r",
           "github.event.pull_request.head.repo.full_name": "o/r", "cancelled()": False, "always()": True,
           "success()": True, "failure()": False}
    for n in _needs(job):
        ctx[f"needs.{n}.result"] = "success"
    ctx.update({"needs.changes.outputs.build": "full", "needs.variants.outputs.released": "false",
                "needs.variants.outputs.superseded": "false"})
    for name in names:
        m = re.fullmatch(r"needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)", name)
        if m and name not in ctx:
            ctx[name] = ""
    bad = []
    for result in UNCHANGED_RESULTS:
        for answer in ("true", "false", ""):
            for action in ("release", "verify"):
                c = dict(ctx, **{f"needs.{u}.result": result, f"needs.{u}.outputs.unchanged": answer,
                                 "needs.changes.outputs.action": action})
                try:
                    runs = _truthy(gh_expr("${{ " + cond + " }}", c))
                except ValueError as e:
                    return [f"its if: cannot be evaluated ({e})"]
                want = not (result == "success" and answer == "true" and action == "release")
                if runs != want:
                    bad.append(f"with {u} {result}, answer {answer!r}, action {action}, the job "
                               f"{'runs' if runs else 'is skipped'}; it must {'run' if want else 'be skipped'} (a "
                               f"release stops only on {u}'s successful answer 'true')")
    return bad


SUPERSEDED_RE = r'rime[-_]nix[-_]release(\.py)?"? superseded\b'
SUPERSEDED_ARGS = ('--run-id "$GITHUB_RUN_ID"', '--branch "$GITHUB_REF_NAME"', '--action "$ACTION"',
                   '--sha "$GITHUB_SHA"', '--force "$FORCE"', '--rollback "$ROLLBACK"', '--out "$GITHUB_OUTPUT"')
SUPERSEDED_ENV = {"FORCE": "${{ inputs.force }}", "ROLLBACK": "${{ inputs.rollback }}"}


def run_name_problems(wf):
    """The run's title is what `superseded` reads to tell a dispatch's action and intent (the runs listing does not
    show inputs): run-name must give "nix-release <action>" plus " (force)" / " (rollback)" when set, for every
    dispatch, "nix-release release" for a push or the daily pickup, and "nix-release refresh" for the daily refresh,
    which must supersede no release (rime_nix_release.RUN_TITLE_RE)."""
    text = wf.get("run-name")
    if not isinstance(text, str):
        return ["run-name: missing (`superseded` tells a verify dispatch from a promote by the run's title)"]
    none = {"inputs.force": None, "inputs.rollback": None}
    cases = [({**run_context("push", None), **none}, "nix-release release"),
             ({**run_context("schedule", "release"), **none}, "nix-release release"),
             ({**run_context("schedule", "refresh"), **none}, "nix-release refresh")]
    for action in ("release", "verify", "refresh", "promote"):
        for force in (False, True):
            for rollback in (False, True):
                cases.append(({**run_context("workflow_dispatch", action), "inputs.force": force,
                               "inputs.rollback": rollback},
                              f"nix-release {action}" + (" (force)" if force else "") + (" (rollback)" if rollback else "")))
    bad = []
    for ctx, want in cases:
        try:
            got = gh_expr(text, ctx)
        except ValueError as e:
            return [f"run-name: cannot be evaluated ({e})"]
        if got != want:
            bad.append(f"run-name: with {ctx} it gives {got!r}, not {want!r}")
    return bad[:4]


def superseded_gate(jobs):
    """A build job's group cancels by arrival, not by commit (nix-release.yml's concurrency comment), so:
      - ONE step runs `rime-nix-release superseded`: the last step of an input job (no concurrency of its own), with
        id `superseded`, no if:, the job's output `superseded` from it, actions: read, this run's ID, branch, action
        and commit, and failing open (`if ! ...; then` a warning; never `|| true`, never fails the job);
      - EVERY build job (one whose group is cancel-in-progress for a dispatch) needs that job and carries the top-level
        term needs.<job>.outputs.superseded != 'true' (so it never enters a group once a newer run builds past this
        one, and does on any other answer, an empty one included)."""
    bad = []
    gates = [(n, i) for n, j in jobs.items() for i, st in enumerate(j.get("steps") or [])
             if any(re.search(SUPERSEDED_RE, ln) for ln in _logical_lines(str(st.get("run", ""))))]
    if len(gates) != 1:
        return [f"one step must run `rime-nix-release superseded`, not {len(gates)}"]
    g, i = gates[0]
    job, steps = jobs[g], jobs[g].get("steps") or []
    st, run = steps[i], str(steps[i].get("run", ""))
    if g not in INPUT_JOBS or job.get("concurrency") is not None:
        bad.append(f"job {g}: `superseded` must run in an input job with no concurrency group of its own")
    if i != len(steps) - 1 or st.get("id") != "superseded" or "if" in st or st.get("continue-on-error"):
        bad.append(f"job {g}: `superseded` must be its last step, id superseded, with no if: or continue-on-error")
    if (job.get("outputs") or {}).get("superseded") != "${{ steps.superseded.outputs.superseded }}":
        bad.append(f"job {g}: its output superseded must be ${{{{ steps.superseded.outputs.superseded }}}}")
    if (job.get("permissions") or {}).get("actions") != "read":
        bad.append(f"job {g}: `superseded` lists this workflow's runs: permissions actions: read")
    cmd = next((ln for ln in _logical_lines(run) if re.search(SUPERSEDED_RE, ln)), "")
    if not re.match(r"if ! timeout [1-9][0-9]{0,2} ", cmd) or "|| true" in run \
            or not all(x in cmd for x in SUPERSEDED_ARGS):
        bad.append(f"job {g}: `superseded` must fail open as `if ! timeout <s> ...; then` a warning (a rate-limited "
                   "API must not run the job past its limit), with " + " ".join(SUPERSEDED_ARGS))
    env = st.get("env") or {}
    for k, v in SUPERSEDED_ENV.items():
        if env.get(k) != v:
            bad.append(f"job {g}: `superseded` needs env {k}: {v} (a dispatch with force or rollback is never "
                       "superseded)")
    term = f"needs.{g}.outputs.superseded != 'true'"
    for n, j in jobs.items():
        c = j.get("concurrency")
        try:
            cancels = isinstance(c, dict) and _truthy(gh_expr(c.get("cancel-in-progress"), {
                "github.ref": "refs/heads/main", "github.event_name": "workflow_dispatch", "inputs.action": "release"}))
        except ValueError:
            cancels = True
        if not cancels:
            continue
        e = _bare(str(j.get("if", "")))
        terms = [re.sub(r"\s+", " ", _bare(t)) for t in _top_level(e, "&&")] \
            if e and _balanced(e) and len(_top_level(e, "||")) == 1 else []
        if g not in _needs(j) or term not in terms:
            bad.append(f"job {n}: a build job must need {g} and carry the top-level term {term}")
    return bad


def matrix_shape(text, jobs):
    """The release is every variant of the flake or nothing (docs/nixos/updates-and-release.md §7): one leg per name the
    flake lists, all of them run to the end, and publish only after a job that needs every leg merged them and ran
    check-stage (every variant of the plan, nothing else)."""
    bad = []
    runs = {n: "\n".join(str(st.get("run", "")) for st in (j.get("steps") or [])) for n, j in jobs.items()}
    if not any(VARIANT_NAMES in ln and "nix eval" in ln and "--json" in ln
               for r in runs.values() for ln in _logical_lines(r)):
        bad.append(f"no job reads the variant set from the flake (nix eval --json {VARIANT_NAMES})")
    if not any(VARIANT_LEGS in ln and "nix eval" in ln and "--json" in ln
               for r in runs.values() for ln in _logical_lines(r)):
        bad.append(f"no job reads the legs from the flake (nix eval --json {VARIANT_LEGS})")
    legs = [n for n, j in jobs.items() if (j.get("strategy") or {}).get("matrix") is not None and not _shard_job(j)]
    if not legs:
        bad.append("no job builds the variants as a matrix")
    for n in legs:
        st = jobs[n]["strategy"]
        if st.get("matrix") != MATRIX_FROM_FLAKE:
            bad.append(f"job {n}: its matrix must be exactly {MATRIX_FROM_FLAKE}")
        if st.get("fail-fast") is not False:
            bad.append(f"job {n}: fail-fast must be false (every failing variant is reported)")
        mp = st.get("max-parallel")
        if not (isinstance(mp, int) and not isinstance(mp, bool) and mp == LEGS_AT_ONCE):
            bad.append(f"job {n}: max-parallel must be {LEGS_AT_ONCE} (LEGS_AT_ONCE, and {OTHER_SLOTS} of "
                       f"the account's {HOSTED_CONCURRENCY} hosted jobs left for the run's checks and PR "
                       f"validation), not {mp!r}")
    for i, ln in enumerate(text.splitlines(), 1):
        code = "" if ln.lstrip().startswith("#") else ln.split(" #", 1)[0]
        if VARIANT_LITERAL_RE.search(code):
            bad.append(f"line {i} names a variant; the matrix comes from the flake only: {ln.strip()[:80]}")
    checked = [n for n, r in runs.items()
               if any(re.search(r'rime-nix-release"? check-stage\b', ln) for ln in _logical_lines(r))
               and any(re.search(r'rime-nix-release"? merge\b', ln) for ln in _logical_lines(r))
               and legs and all(leg in _needs(jobs[n]) for leg in legs)]
    if not checked:
        bad.append("no job needs every variant leg and runs `rime-nix-release merge` then `check-stage`")
    for n, r in runs.items():
        if any(re.search(r'rime-nix-release"? publish\b', ln) for ln in _logical_lines(r)):
            if not any(c in _needs(jobs[n]) for c in checked):
                bad.append(f"job {n}: publishes without needing the job that merged and checked every variant")
    # Nothing to release (rime-nix-release unchanged): the legs stop ONLY when that job SUCCEEDED and answered `true`
    # and the other builds on a release run. Its answer is false on any error, but the job itself can fail (the Nix install, a build, its
    # time limit, a crash before it writes the answer), be cancelled or be skipped: each of those must release. So the
    # whole if: of each is evaluated (unchanged_gate), for every result x answer x action, with every other term true.
    unch = unchanged_jobs(jobs)
    if len(unch) > 1:
        bad.append(f"one job may run `rime-nix-release unchanged`, not {len(unch)}")
    # Every job that builds waits for it and stops with the legs: what the variants share, the evaluation shards, their
    # merge and the release checks. Assemble needs them all, so it stops with them.
    builds = set(legs) | {n for n, j in jobs.items() if any(
        _runs_cmd(st, r'rime-nix-release"? shared\b|' + re.escape(EVAL_EACH) + r" --(shard|merge)\b|"
                  r"nix build\b.* \.#checks\.x86_64-linux\.(" + "|".join(RELEASE_CHECKS) + r")(\s|$)")
        for st in (j.get("steps") or []))}
    for u in unch[:1]:
        for n in sorted(builds):
            if u not in _needs(jobs[n]):
                bad.append(f"job {n}: must need {u}")
            bad += [f"job {n}: {b}" for b in unchanged_gate(jobs[n], u)]
    # ... and it is told which older runs on main are still in flight, from a listing that fails as a whole.
    for u in unch:
        r = runs[u]
        if not all(x in r for x in ('--runs "$t/runs.json" --run-id "$GITHUB_RUN_ID"', UNCHANGED_LISTING,
                                    UNCHANGED_FIELDS, "|| exit 1")):
            bad.append(f"job {u}: `unchanged` must get --runs from {UNCHANGED_LISTING}... as "
                       f"{UNCHANGED_FIELDS} (each call || exit 1) "
                       "and --run-id \"$GITHUB_RUN_ID\"")
    for n, j in jobs.items():
        cond = re.sub(r"\s+", " ", str(j.get("if", "")))
        for u in unch:
            if cond.count(f"needs.{u}.outputs.unchanged") and n not in builds:
                bad.append(f"job {n}: needs.{u}.outputs.unchanged may only stop the jobs that build or check")
    # The schedule's early exit: only a scheduled run may stop before building, and the job that builds what the
    # variants share must wait for the answer and stop on it (otherwise the daily run builds every leg again).
    early = [(n, st) for n, j in jobs.items() for st in (j.get("steps") or [])
             if any(re.search(r'rime-nix-release"? released\b', ln) for ln in _logical_lines(str(st.get("run", ""))))]
    for n, st in early:
        if str(st.get("if", "")).strip() != "github.event_name == 'schedule'":
            bad.append(f"job {n}: `rime-nix-release released` runs only on the schedule "
                       "(if: github.event_name == 'schedule')")
    for n, r in runs.items():
        if any(re.search(r'rime-nix-release"? shared\b', ln) for ln in _logical_lines(r)):
            cond = re.sub(r"\s+", " ", str(jobs[n].get("if", "")))
            if not early or not any(e in _needs(jobs[n]) for e, _ in early) \
                    or not any(f"needs.{e}.outputs.released != 'true'" in cond for e, _ in early):
                bad.append(f"job {n}: must need the early-exit job and stop when its `released` output is 'true'")
    return bad


def check(path):
    text = open(path).read()
    wf = yaml.safe_load(text)
    on = wf.get("on", wf.get(True)) or {}
    bad = []
    if "pull_request_target" in (on if isinstance(on, (dict, list)) else [on]):
        bad.append("pull_request_target is never used")
    if wf.get("permissions") not in ({}, None, "read-all") or isinstance(wf.get("permissions"), dict) and wf["permissions"]:
        bad.append("workflow-level permissions must grant nothing (permissions: {})")
    for t in TEST_ONLY:
        if t in text:
            bad.append(f"{t} is for tests only; it never appears in a workflow")
    if path.endswith("nix-release.yml"):
        bad += concurrency_problems(wf.get("concurrency") or {})
        bad += job_concurrency_problems(wf.get("jobs") or {})
        bad += release_kept_problems(wf)
        bad += schedule_problems(wf)
        bad += downloads_uploaded(wf.get("jobs") or {})
        # The class 2 catalogue ships with the release (§3.1): the closure step names every app build, and the
        # build step runs checks.release-plan, which fails when a buildable catalogue app has no build.
        runs = [str(st.get("run", "")) for job in (wf.get("jobs") or {}).values() for st in (job.get("steps") or [])]
        closure = [r for r in runs if "rime-nix-release\" closure" in r or "rime-nix-release closure" in r]
        # The base job's closure carries the catalogue; a leg's carries one variant (merge unions them).
        if not closure or not any("--catalogue-out" in r for r in closure):
            bad.append("the closure step must pass every catalogue app build (--catalogue-out)")
        # The base job's stage (closure --root: build-time paths among it) is a downloadable artifact: R14 there too.
        if any("--root" in r and "--plan" not in r for r in closure):
            bad.append("a closure with --root (the base job's) must pass --plan (R14 before the artifact upload)")
        # The publish job downloads every variant's stage: it checks the free space before the download, and fails.
        for jname, job in (wf.get("jobs") or {}).items():
            steps = job.get("steps") or []
            if not any("rime-nix-release\" publish" in str(st.get("run", "")) for st in steps):
                continue
            dl = next((i for i, st in enumerate(steps) if str(st.get("uses", "")).startswith("actions/download-artifact@")),
                      None)
            if dl is None or not any("df --output=avail" in str(st.get("run", "")) and "exit 1" in str(st.get("run", ""))
                                     for st in steps[:dl]):
                bad.append(f"job {jname}: publish must check the free disk (df, exit 1) before it downloads the artifact")
            # The older-source guard (rime_nix_release.refuse_older_source): both histories, a full checkout, and the
            # rollback override only from the dispatch input, never written in.
            pub = next(st for st in steps if "rime-nix-release\" publish" in str(st.get("run", "")))
            run_text = str(pub.get("run", ""))
            if "--os-history \"$GITHUB_WORKSPACE\"" not in run_text or "--shell-history" not in run_text:
                bad.append(f"job {jname}: publish must pass --os-history \"$GITHUB_WORKSPACE\" and --shell-history")
            co = next((st for st in steps if str(st.get("uses", "")).startswith("actions/checkout@")), None)
            if co is None or (co.get("with") or {}).get("fetch-depth") != 0:
                bad.append(f"job {jname}: publish's checkout must be full history (fetch-depth: 0)")
            override = [ln.strip() for ln in run_text.splitlines() if "--allow-older-source" in ln]
            if override != [ROLLBACK_LINE] or (pub.get("env") or {}).get("ROLLBACK") != "${{ inputs.rollback }}":
                bad.append(f"job {jname}: --allow-older-source only as `{ROLLBACK_LINE}`, with ROLLBACK from "
                           "inputs.rollback")
            # The first-attempt refusal: a command line of its own (not a comment), ending in exit 1, before the
            # override, with RUN_ATTEMPT from github.run_attempt.
            cmds = _logical_lines(run_text)
            once = [i for i, ln in enumerate(cmds) if ln.startswith(ROLLBACK_ONCE) and ln.endswith("; exit 1; fi")]
            at = [i for i, ln in enumerate(cmds) if ln == ROLLBACK_LINE]
            if not once or not at or once[0] > at[0] \
                    or (pub.get("env") or {}).get("RUN_ATTEMPT") != "${{ github.run_attempt }}":
                bad.append(f"job {jname}: a rollback must be refused on a re-run: `{ROLLBACK_ONCE}... exit 1; fi` "
                           f"before `{ROLLBACK_LINE}`, with RUN_ATTEMPT from github.run_attempt")
        # deltas exits 3 when a staged NAR does not read back as closure.json says: the merged stage is broken and
        # the job must fail there, not ship it "without deltas" (rime_nix_release.STAGE_BROKEN_EXIT).
        deltas = [r for r in runs if "rime-nix-release\" deltas" in r or "rime-nix-release deltas" in r]
        if not deltas or not all(re.search(r'if \[ "\$rc" -eq 3 \]; then\n[^\n]*\n\s*exit 1\n', r) for r in deltas):
            bad.append("the deltas step must fail the job when deltas exits 3 (a broken merged stage)")
        # A real build with an out-link the closure step reads, not only the dry run's mention of it.
        lines = [ln for r in runs for ln in r.splitlines()]
        if not any("nix build" in ln and ".#rime-release-catalogue" in ln and "--dry-run" not in ln
                   and "--out-link" in ln for ln in lines):
            bad.append("the build step must build .#rime-release-catalogue (an out-link, not a dry run)")
        if not any("checks.x86_64-linux.release-plan" in r for r in runs):
            bad.append("the build step must run checks.x86_64-linux.release-plan")
        bad += skip_safe(wf.get("jobs") or {}, advisory=unchanged_jobs(wf.get("jobs") or {}))
        bad += superseded_gate(wf.get("jobs") or {})
        bad += run_name_problems(wf)
        bad += matrix_shape(text, wf.get("jobs") or {})
        bad += release_checks(wf.get("jobs") or {})
    for name, job in (wf.get("jobs") or {}).items():
        where = f"job {name}"
        steps = job.get("steps") or []
        uses = [job["uses"]] if "uses" in job else []
        uses += [s["uses"] for s in steps if "uses" in s]
        for u in uses:
            if not (u.startswith("./") or SHA_PIN.match(u)):
                bad.append(f"{where}: {u} is not pinned by commit SHA")
        for s in steps:
            run = str(s.get("run", ""))
            if re.search(r"\$\{\{\s*(inputs\.|github\.event\.)", run):
                bad.append(f"{where}: a run: script expands ${{{{ inputs/github.event }}}} (use env:)")
        perms = job.get("permissions") or {}
        signer = isinstance(perms, dict) and perms.get("id-token") == "write"
        env = job.get("environment")
        env = env.get("name") if isinstance(env, dict) else env
        cond = str(job.get("if", ""))
        jtext = yaml.safe_dump(job)
        names_secret = any(s in jtext for s in SECRETS)
        runs_on = job.get("runs-on")
        if signer:
            if runs_on is None or not hosted(runs_on):
                bad.append(f"{where}: a signer (id-token: write) must run on a GitHub-hosted runner")
            if not main_only(cond):
                bad.append(f"{where}: a signer must be restricted to refs/heads/main in its if:")
            if env != "nix-release":
                bad.append(f"{where}: a signer must run in the nix-release environment")
        if any(u.endswith("/nix-kernel-sign.yml") for u in uses) and not main_only(cond):
            bad.append(f"{where}: a caller of nix-kernel-sign.yml must be restricted to refs/heads/main in its if:")
        if runs_on is not None and not hosted(runs_on):
            if FORK_GUARD not in cond:
                bad.append(f"{where}: a self-hosted job must carry the fork-PR guard")
            if env == "nix-release" or names_secret:
                bad.append(f"{where}: a self-hosted job must never name nix-release or its secrets")
        if names_secret and env != "nix-release":
            bad.append(f"{where}: names a nix-release secret outside the nix-release environment")
        if names_secret and not main_only(cond):
            bad.append(f"{where}: a job naming a nix-release secret must be restricted to refs/heads/main in its if:")
        if path.endswith("nix-release.yml"):
            bad += [f"{where}: {b}" for b in payload_order(steps)]
            if runs_on is not None and hosted(runs_on):
                bad += [f"{where}: {b}" for b in userns_first(steps)]
            bad += [f"{where}: {b}" for b in substitutes_published(steps)]
            bad += [f"{where}: {b}" for b in gate_wrapped(steps)]
            bad += [f"{where}: {b}" for b in plan_and_payload_sources(steps)]
            bad += [f"{where}: {b}" for b in uploads_overwrite(steps)]
            if _trusts_gate(steps):
                bad += [f"{where}: {b}" for b in gate_url(wf, job)]
    return bad


def main(paths):
    bad = [f"{p}: {b}" for p in paths for b in check(p)]
    for b in bad:
        print(b)
    if not bad:
        print(f"ok: {len(paths)} workflow(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
