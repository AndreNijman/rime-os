# The release tool without a network or a VM: unit tests, the workflow's security shape, actionlint, shellcheck,
# the release plan for the real variants, and mutants that prove each of those can fail.
{ pkgs, self }:

let
  release = import ../release { inherit pkgs self; };
  py = pkgs.python3.withPackages (ps: [ ps.jsonschema ps.pyyaml ]);
  src = ../release;
  workflows = ../../.github/workflows;
in
pkgs.runCommand "rime-release-unit"
{
  # git: SourceAncestry builds real histories (publish's older-source guard)
  # util-linux: setsid, for free-disk.sh
  nativeBuildInputs = [ py pkgs.openssl pkgs.actionlint pkgs.shellcheck pkgs.gnugrep pkgs.zstd pkgs.git pkgs.util-linux ];
  plan = release.rime-release-plan;
  nextReleaseId = "${release.rime-nix-release}/libexec/rime-nix-release/next-release-id";
} ''
  set -euo pipefail
  cp -r ${src} rel
  chmod -R u+w rel
  export RIME_NEXT_RELEASE_ID=$nextReleaseId HOME=$TMPDIR

  echo "== unit tests"
  (cd rel && python3 -m unittest -v test_rime_nix_release 2>&1 | tail -n 60)
  (cd rel && python3 -m unittest test_rime_nix_release >/dev/null 2>&1)
  # skipped tests would be a silent pass: there must be none here (jsonschema, openssl and the script are present)
  (cd rel && python3 -m unittest -v test_rime_nix_release 2>&1 | grep -c ' skipped' >/dev/null) \
    && { echo "FAIL: a unit test was skipped"; exit 1; }

  echo "== unit tests of the cache gate"
  (cd rel && python3 -m unittest -v test_cache_gate 2>&1 | tail -n 60)
  (cd rel && python3 -m unittest test_cache_gate >/dev/null 2>&1)
  (cd rel && python3 -m unittest -v test_cache_gate 2>&1 | grep -c ' skipped' >/dev/null) \
    && { echo "FAIL: a cache gate test was skipped"; exit 1; }
  echo "== mutants of the cache gate: its suite must fail against each"
  # gmutant NAME OLD NEW [N]: replaces the Nth occurrence of OLD (default the first); a missing one fails the check
  gmutant() {
    local name="$1" old="$2" new="$3" nth="''${4:-1}"
    grep -F -- "$old" rel/cache_gate.py >/dev/null || { echo "FAIL: gate mutant $name: pattern not found"; exit 1; }
    OLD="$old" NEW="$new" NTH="$nth" python3 -c '
import os, sys
s, old = open("rel/cache_gate.py").read(), os.environ["OLD"]
i = -1
for _ in range(int(os.environ["NTH"])):
    i = s.find(old, i + 1)
    if i < 0:
        sys.exit("occurrence " + os.environ["NTH"] + " not found")
open("gate-mutant.py", "w").write(s[:i] + os.environ["NEW"] + s[i + len(old):])'
    if (cd rel && RIME_CACHE_GATE_MODULE=$PWD/../gate-mutant.py python3 -m unittest test_cache_gate >/dev/null 2>&1); then
      echo "FAIL: gate mutant '$name' survived"; exit 1
    fi
    echo "killed: $name"
  }
  gmutant "a path the cache does not hold is sent to Pages" 'if m and m.group(1) not in self.hashes:' 'if False:'
  gmutant "an empty index is served" 'if not hashes:' 'if False:'
  gmutant "the gate's status line on the wrapped command's stdout" "
              file=sys.stderr, flush=True)
        return 0" " flush=True)
        return 0"
  gmutant "a listing without nix-cache-info is served" 'if "nix-cache-info" not in names:' 'if False:'
  gmutant "the listing is asked again at once" '            sleep(delay)' '            pass'
  gmutant "a 404 is retried" 'return "transient" if c == 429 or 500 <= c <= 599 else "fatal"' 'return "transient"'
  gmutant "a dropped connection fails the release" 'if any(t in rest for t in TRANSPORT):' 'if False:'
  gmutant "Nix's follow-on errors retried alone" \
    'if not seen:  # follow-ons alone' 'if False:  # follow-ons alone'
  gmutant "a builder that failed counts as a follow-on" \
    'errors[-1][1] = "follow-on" if DEPENDENCY_FAILED_RE.match(ln) else None' 'errors[-1][1] = "follow-on"'
  gmutant "a 416 is retried without a resume" 'if c == 416 and m.group(1) in resumed:' 'if c == 416:'
  gmutant "a resumed download is not noticed" '            resumed.add(r.group(1))' '            pass'
  gmutant "unrealised references fail the release" '             "could not be realised")' '             )'
  gmutant "cache.nixos.org errors are never retried" '    if env.get("UPSTREAM_CACHE"):' '    if False:'
  gmutant "retry without a bound" 'if n == tries:' 'if False:'
  gmutant "the gate checked only before later tries" '        before()
        code, lines = run(cmd)' '        if n > 1:
            before()
        code, lines = run(cmd)'
  gmutant "a gate for another cache is used" 'if h and h.get("cache") == a.cache.rstrip("/") and h.get("narinfos", 0) > 0:' \
    'if h and h.get("narinfos", 0) > 0:'
  gmutant "a gate for another cache is taken while waiting for a start" \
    'if h and h.get("cache") == a.cache.rstrip("/") and h.get("narinfos", 0) > 0:' \
    'if h and h.get("narinfos", 0) > 0:' 2
  gmutant "retry runs Nix with no gate answering" '    if a.gate:
        return lambda: require(a)' '    if False:
        return lambda: require(a)'
  gmutant "the gate listens beyond loopback" 'u.hostname not in ("127.0.0.1", "localhost")' 'False'
  # a git command that stalls (runs 50376067131 and 50399926020: one leg each waited 300 s on a gate that printed
  # nothing) is bounded and asked again; ensure restarts a start that died and says what became of each
  gmutant "a git command without a time limit" 'timeout=limit, env=env)' 'env=env)'
  gmutant "a stalled git ends the listing" 'raise Refused(f"{what} did not finish in {limit:.0f} s")' 'raise'
  gmutant "a git command given more than the listing has left" 'limit = min(GIT_TIMEOUT, left)' 'limit = GIT_TIMEOUT'
  gmutant "a backoff past the listing's budget" 'if n == tries or clock() + delay >= deadline:' 'if n == tries:'
  gmutant "git may wait for credentials" 'timeout=limit, env=env)' 'timeout=limit)'
  gmutant "a failed rev-parse is taken" 'if head.returncode != 0 or not head.stdout.strip():' 'if False:'
  gmutant "a process that left git's group is waited for" 'p.communicate(timeout=STOP_GRACE)' 'p.communicate()'
  gmutant "git groups are not tracked" '    _GROUPS.add(p.pid)' '    pass'
  gmutant "a stopped gate leaves its git running" '    for pgid in list(_GROUPS):
        _killpg(pgid)' '    pass'
  gmutant "the gate does not handle TERM" '    signal.signal(signal.SIGTERM, _stop)
' '''
  gmutant "a gate is stopped with KILL only" '    child.terminate()
    try:' '    child.kill()
    try:'
  gmutant "a dead start is restarted with too little time" \
    'if len(starts) < ENSURE_STARTS and end - now < START_MIN:' 'if False:'
  gmutant "a repository that is not a cache is started again" 'if code == EXIT_NOT_A_CACHE:' 'if False:'
  gmutant "not a cache exits like any refusal" '        return EXIT_NOT_A_CACHE' '        return 1'
  gmutant "git without its low-speed abort" \
    'GIT_LOW_SPEED = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=15"]' 'GIT_LOW_SPEED = []'
  gmutant "a timed-out git leaves its helpers running" '            _killpg(p.pid)' '            p.kill()'
  gmutant "a gate that died is not started again" \
    'while len(starts) < ENSURE_STARTS and now < end:' 'while not starts and now < end:'
  gmutant "starts without a bound" 'while len(starts) < ENSURE_STARTS and now < end:' 'while now < end:'
  gmutant "a start that never answers is left running" '            stop(child)
            starts.append(' '            starts.append('
  gmutant "the refusal without the exit status" 'exited with status {code} after' 'exited after'
  gmutant "the refusal without the gate's log" 'Its log, {log}:\n{tail}")' 'Its log, {log}")'
  gmutant "the refusal without why no further start was made" "starts + ([why] if why else [])" "starts"
  gmutant "a recovered start leaves no trace in the job's log" \
    '[:12]}; its log:\n{_read_from(log, before)}"' '[:12]}"'
  gmutant "the job's log repeats earlier starts" 'before = os.path.getsize(log)' 'before = 0'
  gmutant "the gate's log empty until it lists" \
    '    print(f"cache_gate: listing {a.index_repo}' '    (lambda *a, **k: None)(f"cache_gate: listing {a.index_repo}'

  # Each mutant runs the whole suite (about 7 s), so they run NIX_BUILD_CORES at once (at most 8): one at a time, the
  # ~110 of them were most of this check's 20 minutes in run 49596721618. Each writes its own mutants/<n>.py and its
  # verdict to mutants/<n>.result; every verdict is read after the last one finished, and a missing one fails. Controls
  # (the tool itself, run in the same pool) must SURVIVE, so a suite that fails only because of the load is caught.
  echo "== mutants of the tool: the suite must fail against each"
  par=''${NIX_BUILD_CORES:-1}
  [[ "$par" =~ ^[1-9][0-9]*$ ]] || par=1
  [ "$par" -le 8 ] || par=8
  # The tool imports delta/rime_delta.py from beside itself: without this link every mutant failed the Deltas tests
  # on an ImportError, so every one was "killed" whatever it changed (the controls below found it).
  mkdir mutants
  ln -s ../rel/delta mutants/delta
  nmut=0
  mutant() {
    local name="$1" old="$2" new="$3" expect="''${4:-killed}"
    grep -F -- "$old" rel/rime_nix_release.py >/dev/null || { echo "FAIL: mutant $name: pattern not found"; exit 1; }
    nmut=$((nmut + 1))
    OLD="$old" NEW="$new" OUT="mutants/$nmut.py" python3 -c '
import os
s = open("rel/rime_nix_release.py").read()
open(os.environ["OUT"], "w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))'
    printf '%s\n' "$name" > "mutants/$nmut.name"
    printf '%s\n' "$expect" > "mutants/$nmut.expect"
    while [ "$(jobs -rp | wc -l)" -ge "$par" ]; do wait -n; done
    (
      if (cd rel && RIME_NIX_RELEASE_MODULE=$PWD/../mutants/$nmut.py RIME_NIX_RELEASE_SCHEMAS=$PWD \
            python3 -m unittest test_rime_nix_release >/dev/null 2>&1); then
        echo survived > "mutants/$nmut.result"
      else
        echo killed > "mutants/$nmut.result"
      fi
    ) &
  }
  mutant "control: the tool unchanged (first)" 'def ' 'def ' survived
  mutant "reference indices unchecked" \
    'if not isinstance(r, list) or not all(ok_index(x) for x in r):' 'if not isinstance(r, list):'
  mutant "boot path outside the closure accepted" 'elif boot[k] not in clo:' 'elif False:'
  mutant "any signer accepted" 'if sans[0] not in signers:' 'if False:'
  mutant "any OIDC issuer accepted" 'if got != issuer:' 'if False:'
  mutant "a reissue may repeat the ID of another candidate" '        if not held:' '        if True:'
  mutant "a channel may move backwards" 'if parse_release(new_rel) < parse_release(old_rel):' 'if False:'
  mutant "the signed digest is not compared" \
    'if (crit.get("image") or {}).get("docker-manifest-digest") != digest:' 'if False:'
  mutant "nix32 bit order" 'out[i] |= (d << j) & 0xFF' 'out[i] |= (d << (7 - j)) & 0xFF'
  mutant "a path the cache lacks fails the whole query" \
    'if recursive or not absent or not absent <= set(chunk):' 'if True:'
  mutant "split refuses on the first answer" \
    'while (gaps := unserved_refs()) and misses < SPLIT_RECHECKS and rounds < SPLIT_ROUNDS:' 'while False:'
  mutant "split rechecks without a round limit" 'and rounds < SPLIT_ROUNDS:' ':'
  mutant "a failed recheck stops the split" 'except Refused as e:  # a failed query' 'except KeyError as e:  # a failed query'
  mutant "split asks again but keeps nothing" 'up_set |= found' 'pass'
  mutant "split adds an unserved reference" 'found = {g for g in gaps if served(again.get(g), g)}' 'found = set(gaps)'
  mutant "verify gives up on the first failure" 'if n == VERIFY_TRIES:' 'if True:'
  mutant "verify passes after its last try" 'if p.returncode == 0:' 'if p.returncode == 0 or n == VERIFY_TRIES:'
  mutant "served signatures asked of the public cache again" '"--store", f"file://{d}",' '"--store", "https://cache.rimeos.com",'
  mutant "served narinfos lose their Sig lines" '[f"Sig: {sig}" for sig in info.get("signatures") or []]' '[]'
  mutant "a narinfo never read is passed over" 'missing = [p for p in paths if not info.get(p)]' 'missing = []'
  mutant "verify quotes its progress" 'if ln.strip() and not ln.startswith("checking '"'"'")]' 'if ln.strip()]'
  mutant "SigV4 signing key without its terminator" \
    'for part in (date, region, service, "aws4_request"):' 'for part in (date, region, service):'
  # the GitHub backend
  mutant "an uploaded asset is sent again" 'if x.get("state") == "uploaded" and x.get("size") == size:' 'if False:'
  mutant "a broken asset is kept" 'if x.get("state") == "uploaded" and x.get("size") == size:' 'if True:'
  mutant "a full release takes more assets" 'if len(p[2]) < self.max_assets), None)' 'if True), None)'
  mutant "the narinfo URL is not rewritten" 'line, n = "URL: " + url, n + 1' 'n = n + 1'
  mutant "a narinfo with another NarHash binds" \
    'if sri(ni.get("NarHash", "")) != sri(want["nar_hash"]):' 'if False:'
  mutant "a NAR of 2 GiB is uploaded" 'if os.path.getsize(path) > GH_MAX_ASSET:' 'if False:'
  mutant "upstream paths marked as Rime's" \
    'entry["origin"] = "upstream" if p in upstream["paths"] else "rime"' 'entry["origin"] = "rime"'
  mutant "a path that may not be redistributed is published (R14)" \
    'leaked = sorted(banned & set(clo["paths"]))' 'leaked = []'
  mutant "a device build names an output" \
    'if not c["out"].endswith(".drv"):' 'if False:'
  mutant "publish uploads before its R14 refusal" \
    'refuse_non_redistributable(load_artifact(a.artifact)[0], plan)' 'None'
  mutant "a system larger than its published floor is released" 'if need > gb * 10**9:' 'if False:'
  mutant "check-stage skips the floors" \
    '    refuse_outgrown_floors(clo, plan)' '    pass'
  mutant "a test variant is published" \
    'if not v.get("publishable") and not allow_test_variants:' 'if False:'
  mutant "the push hook runs in a real publish" \
    'return os.environ.get("RIME_TEST_BEFORE_PUSH") if a.test_signing else None' \
    'return os.environ.get("RIME_TEST_BEFORE_PUSH")'
  mutant "a NAR URL on the Pages origin passes" 'if u.netloc == origin:' 'if False:'
  # deltas (docs/nixos/delta.md §7)
  mutant "a delta file with another sha256 binds" \
    'if "sha256-" + base64.b64encode(digest).decode() != e["file_hash"] or nix32_raw(digest) + ".delta" != name:' \
    'if False:'
  mutant "a delta over the ratio is published" \
    'elif not sizes.get(p) or e["file_size"] > max_ratio * sizes[p]:' 'elif not sizes.get(p):'
  mutant "a delta file outside its release" \
    'if not isinstance(e.get("file"), str) or not DELTA_FILE_RE.match(e["file"]):' \
    'if not isinstance(e.get("file"), str):'
  mutant "a delta that does not rebuild the NAR is kept" \
    'if d.wait() != 0 or "sha256-" + base64.b64encode(h.digest()).decode() != sri(new_hash):' 'if d.wait() != 0:'
  # the matrix (nix-release.yml): every variant or nothing, one build per path
  mutant "publish uploads a release without every variant" \
    'refuse_incomplete(load_artifact(a.artifact)[0], plan)' 'None'
  mutant "a stage with a variant missing passes" '    if have != want:' '    if False:'
  mutant "a plan with no variants passes" 'raise Refused("the plan names no variants")' 'pass'
  mutant "merge keeps the first of two builds of one path" 'if p in paths and paths[p] != entry:' 'if False:'
  mutant "merge takes a variant from two legs" '            if n in variants:' '            if False:'
  mutant "merge publishes a Rime path nobody staged" '    if lacking:' '    if False:'
  mutant "a leg skips a path the base built differently" \
    'if (mine["nar_hash"] != theirs["nar_hash"] or mine["nar_size"] != theirs["nar_size"]' \
    'if (False'
  mutant "a derivation one variant needs is built in the base job" 'if count[d] >= 2 and d not in tops' 'if count[d] >= 1 and d not in tops'
  mutant "the dry run's count unchecked" '    if len(out) != want:' '    if False:'
  mutant "a download becomes a root of the base stage" \
    'shared = [d for d in shared if d not in fixed]' 'shared = list(shared)'
  mutant "the base stage skips R14" 'refuse_non_redistributable(doc, load_json(a.plan))' 'None'
  mutant "the leg's substituter never verified" \
    'run(NIX + ["store", "verify", "--no-contents", "--store", url, "--sigs-needed", "1",' \
    'list(NIX + ["store", "verify", "--no-contents", "--store", url, "--sigs-needed", "1",'
  # transient HTTP failures of the public checks (one timed-out HEAD failed the 2026-12-14 release on main)
  mutant "a timed-out request fails the release" 'HTTP_TRIES = 5' 'HTTP_TRIES = 1'
  mutant "a 404 is asked again" '    if e.code == 429 or 500 <= e.code <= 599:' '    if True:'
  # a 403 is asked again only when it is GitHub's rate limit, after the wait it names (capped), a bounded number of times
  mutant "every 403 asked again" \
    '        return None if wait is None else min(wait, HTTP_RATE_WAIT)' '        return min(wait or 1, HTTP_RATE_WAIT)'
  mutant "a rate-limit wait without a cap" \
    '        return None if wait is None else min(wait, HTTP_RATE_WAIT)' '        return wait'
  mutant "a rate-limited 403 is not asked again" '    if e.code == 403:' '    if False:'
  mutant "a rate-limited 403 fails a delta base's download at once" \
    '            if wait is None or n == HTTP_TRIES:' '            if True:'
  mutant "the HTTP retries are unbounded" '            if n == HTTP_TRIES:
                raise Refused(f"{url}: {why} (asked {HTTP_TRIES} times)")' '            if False:
                pass'
  # a re-run of a publish that stopped after pushing the manifest tag
  mutant "a re-run reports a never-offered manifest as released" \
    'return now is not None and parse_release(now["release"]) >= parse_release(m["release"])' 'return True'
  mutant "an offered manifest without every variant is called released" \
    '    refuse_missing_variants(tag, m, list(plan.get("variants") or {}))' '    pass'
  # the scheduled run's early exit (released)
  mutant "the early exit skips a manifest without every variant" \
    '            refuse_missing_variants(tag, m, names)' '            pass'
  mutant "the early exit skips a manifest the channel does not offer" \
    '            if offers(offered, a.channel, m):' '            if True:'
  mutant "a registry error ends the run early" \
    "        why = f\"cannot call it released: {type(e).__name__}: {e}\"" "        released, why = True, str(e)"
  mutant "an unexpected error fails the early exit instead of building" \
    '    except Exception as e:  # noqa: BLE001 - every failure to prove "released"' \
    '    except (Refused, OSError, subprocess.SubprocessError) as e:  # noqa: BLE001 - every failure to prove "released"'
  mutant "a re-run lifts a halt" '    if entry and entry.get("halt"):' '    if False:'
  mutant "a roots file line that is not a store path reaches Nix" '                if not valid_store_path(ln):' '                if False:'
  # run 49315656345: two narinfos of one stage name one content-addressed NAR
  mutant "a NAR two paths share is placed twice" '        if ni["URL"] in placed:' '        if False:'
  mutant "a NAR name with other bytes is taken" 'or sha256_file_raw(src) != digest' 'or False'
  mutant "a NAR name whose FileHash disagrees is taken" 'want_hash != "sha256:" + nix32_raw(digest)' 'False'
  # the assemble job's store does not hold the release: deltas read the new NARs from the stage
  mutant "deltas ask the host's store for a new Rime path" '                if p in staged:' '                if False:'
  mutant "a stage NAR is used unchecked" 'raise StageNarBroken(f"{src}: not the NAR closure.json names")' 'pass'
  mutant "one path without its NAR ends every delta" \
    '                return None, "local-nar" if p in staged else "store-nar", f"no NAR of the new path: {e}"' \
    '                raise'
  mutant "a GitHub rate limit is not waited out" '                if wait is not None and waited + wait <= RATE_LIMIT_BUDGET:' '                if False:'
  mutant "every 403 is taken for a rate limit" '    else:
        return None
    return max(1, min(RATE_LIMIT_MAX_WAIT, wait))' '    else:
        wait = 60
    return max(1, min(RATE_LIMIT_MAX_WAIT, wait))'
  mutant "a 429 whose body names no rate limit fails at once" \
    'elif "secondary rate limit" in text or code == 429:' 'elif "secondary rate limit" in text or (code == 429 and "rate limit" in text):'
  mutant "rate-limit waits without a budget" '                if wait is not None and waited + wait <= RATE_LIMIT_BUDGET:' '                if wait is not None:'
  mutant "Retry-After ignored" '    if retry_after is not None and retry_after.strip().isdigit():' '    if False:'
  mutant "a lagging Pages deploy asked for every narinfo each pass" '            if len(todo) > 1:' '            if False:'
  mutant "the first Pages pass asks every narinfo" '            if len(todo) > 1:' '            if passes and len(todo) > 1:'
  mutant "small paths fetch inside a zstd slot" '            < small_limit' '            < 0'
  mutant "parallel delta paths share one scratch directory" \
    '        tmp = tempfile.mkdtemp(dir=a.tmp or None, prefix="rime-delta-")' \
    '        tmp = os.path.join(a.tmp, "shared")
        os.makedirs(tmp, exist_ok=True)'
  mutant "bases skipped on a rate limit not counted" '    if transient[0]:' '    if False:'
  mutant "a rate-limited narinfo called missing" '            if code in (404, 410):' '            if True:'
  mutant "the upstream cache asked every path's size" 'only=pairs)' 'only=None)'
  mutant "the early delta upload left running past the public check" 'early.join()  # never two' 'None  # never two'
  mutant "a served narinfo asked about again" '            todo = [p for p in todo if p in bad]' '            todo = list(rime)'
  mutant "Pages passes without backoff" '            pause = min(PAGES_RETRY_MAX, pause * 2)' '            pause = PAGES_RETRY_FIRST'
  mutant "Pages queried at Nix's 25 connections" '            got = nix_path_info(todo, store=public, connections=PAGES_CONNECTIONS)' '            got = nix_path_info(todo, store=public)'
  mutant "a shared NAR asked about once per path" '        urls.setdefault(url, []).append(path)' '        urls.setdefault(url + "#" + path, []).append(path)'
  mutant "a re-run of an older run moves the channel back" \
    '    refuse_older_source(a, prev_manifest)  # before the release ID and before anything is uploaded' '    pass'
  mutant "a resumed older release moves the channel back" '    refuse_older_source(a, now)' '    pass'
  mutant "ancestry asked the wrong way round" '    rc = g("merge-base", "--is-ancestor", old, new).returncode' \
    '    rc = g("merge-base", "--is-ancestor", new, old).returncode'
  mutant "a shallow clone taken as proof" '    if p.stdout.strip() != b"false":' '    if False:'
  mutant "a git error taken as an ancestor" '    return f"{old} is not in the history of {new}"' '    return None'
  mutant "the rollback override always on" '    if getattr(a, "allow_older_source", False):' '    if True:'
  mutant "rime-shell never checked" '    for key, flag in (("rime_os", "--os-history"), ("rime_shell", "--shell-history")):' \
    '    for key, flag in (("rime_os", "--os-history"),):'
  mutant "no history taken as proof" '        return "no history was given to show that"' '        return None'
  mutant "a manifest without its source reaches git" \
    '        old = offered_source(prev, key, f"what {a.channel} offers")' '        old = src.get(key)'
  mutant "a rollback over an edge without its source is a traceback" \
    '"os": offered_source(edge, "rime_os", "what edge offers"),' '"os": edge["source"]["rime_os"],'
  mutant "a promisor clone fetches the commit it is asked about" 'env = dict(os.environ, GIT_NO_LAZY_FETCH="1")' 'env = dict(os.environ)'
  mutant "a broken stage only warns" '    if failed.get("stage-nar"):' '    if False:'
  mutant "a failed delta without its warning" '    if failed:
        # stdout' '    if False:
        # stdout'
  mutant "a broken stage NAR counted as a local failure" '                return None, "stage-nar", f"no NAR of the new path: {e}"' '                return None, "local-nar", f"no NAR of the new path: {e}"'
  mutant "a full --tmp fails assemble" '"local-nar" if p in staged else "store-nar"' '"stage-nar" if p in staged else "store-nar"'
  mutant "a full disk blamed on the stage" '                raise StageNarBroken(why)
            raise Refused(why)' '                raise StageNarBroken(why)
            raise StageNarBroken(why)'
  mutant "a broken stage exits 1 like any refusal" 'return getattr(e, "exit_code", 1)' 'return 1'
  mutant "merge links wherever a narinfo's URL points" \
    'why = narinfo_binds(ni, p, clo["paths"][p]) or staged_nar_url_problem(ni)' 'why = narinfo_binds(ni, p, clo["paths"][p])'
  mutant "a malformed narinfo in merge is a traceback" 'except ValueError as e:
                raise Refused(f"{art} stage {f}: {e}")' 'except KeyError as e:
                raise Refused(f"{art} stage {f}: {e}")'
  mutant "an unreachable delta's error ends publish" "
        except Refused as err:
            return str(err)" "
        except KeyError as err:
            return str(err)"
  mutant "the live tag moves before the signature" \
    'got = reg.push(src_dir, PENDING_PREFIX + tag)' 'got = reg.push(src_dir, tag)'
  # nothing to release: unchanged only when every toplevel, component and catalogue entry is what edge offers
  mutant "unchanged ignores a moved toplevel" '        if pv["toplevel"] != top:' '        if False:'
  mutant "unchanged ignores the components" '        if comps != published:' '        if False:'
  mutant "unchanged ignores the catalogue" '        return "the catalogue changed"' '        return None'
  mutant "unchanged ignores a new variant" '    if have != want:' '    if False:'
  mutant "unchanged when the check cannot answer" \
    '        why = f"cannot call it unchanged: {type(e).__name__}: {e}"' '        unchanged = True'
  # the NAR URLs are asked several at once, every one of them
  mutant "a NAR URL left unasked" \
    '        codes = dict(zip(urls, pool.map(http_reachable, urls)))' '        codes = dict(zip(urls, pool.map(http_reachable, list(urls)[:-1])))'
  mutant "a NAR URL that does not answer accepted" '        if codes[url] != 200:' '        if False:'
  mutant "unchanged with an older run in flight" '        if older:' '        if False:'
  mutant "a finished older run counts as in flight" \
    'if int(r["id"]) < int(run_id) and r.get("status") != "completed"' 'if int(r["id"]) < int(run_id)'
  mutant "a refresh in flight makes every push a release" \
    '                  and run_title_action(r.get("display_title")) != "refresh")' '                  )'
  mutant "only a run titled release counts as in flight" \
    'run_title_action(r.get("display_title")) != "refresh")' 'run_title_action(r.get("display_title")) == "release")'
  mutant "the offer ignores a halt set meanwhile" '    if a != b:  # the whole entry' \
    '    if (a or {}).get("digest") != (b or {}).get("digest"):  # the whole entry'
  # delta bases fetched from the caches, checked against the signed manifest's hash
  mutant "a fetched base accepted whatever its bytes" '        if os.path.getsize(dest) == int(nar_size) and \' \
    '        if True or \'
  mutant "a base this host lacks is not fetched" '            nar_from_cache(path, dest, nar_hash, nar_size, caches)' '            raise'
  mutant "an xz NAR left compressed" \
    'NAR_DECOMPRESS = {"zstd": ["zstd", "-q", "-d", "-c"], "xz": ["xz", "-q", "-d", "-c"]}' \
    'NAR_DECOMPRESS = {"zstd": ["zstd", "-q", "-d", "-c"], "xz": ["cat"]}'
  # the ordering guard: the channel document is read again just before the push (rime_nix_release.offer)
  mutant "an older run offers after a newer one moved the channel" \
    '    why = channel_moved(a.channel, cur_doc, live_doc)' '    why = None'
  mutant "the channel document written from the one read at the start" \
    '    doc = next_channels(live_doc, a.repo' '    doc = next_channels(cur_doc, a.repo'
  mutant "an offer over an older live document" \
    '    if then is not None and (now is None or int(now["serial"]) < int(then["serial"])):' '    if False:'
  mutant "a re-run offers a manifest without every variant" \
    '    refuse_incomplete({"variants": {n: {"toplevel": m["paths"][v["toplevel"]]["path"]}' \
    '    ({"variants": {n: {"toplevel": m["paths"][v["toplevel"]]["path"]}'
  # a delta base's NAR only from the cache or an https URL its narinfo names, never a local file
  mutant "a narinfo may point at a local file" '        if u.scheme != "https" or not u.netloc:' '        if False:'
  mutant "a relative narinfo URL may leave the cache" \
    '    if urllib.parse.urlparse(joined).scheme not in ("http", "https") or not joined.startswith(base + "/"):' \
    '    if urllib.parse.urlparse(joined).scheme not in ("http", "https"):'
  # deltas made against an older release than edge's (an older run published meanwhile) are bound one by one
  mutant "every delta dropped when a release was published meanwhile" \
    '    if d.get("from") != prev["release"]:' '    if d.get("from") != prev["release"]:
        return []'
  # nothing to release also compares what no closure shows, and force releases
  mutant "unchanged ignores the cache URL and keys" '    if m.get("cache") != cache:' '    if False:'
  mutant "unchanged ignores the release tool and the payload tools" \
    '    if (notes or {}).get(INPUTS_ANNOTATION) != inputs:' '    if False:'
  mutant "unchanged ignores the manifest schema" '    if m.get("schema") != 1:' '    if False:'
  mutant "force does not release" '    if getattr(a, "force", False):' '    if False:'
  mutant "publish records no release inputs" \
    '        INPUTS_ANNOTATION: release_inputs(this_tool(), getattr(a, "payload_tools", None)),' '        "x": "y",'
  mutant "publish records the tool but not the payload tools" \
    'release_inputs(this_tool(), getattr(a, "payload_tools", None))' 'release_inputs(this_tool(), None)'
  # superseded: by a newer, unfinished run of this branch and action on this commit or a descendant, failing open
  mutant "a newer run on an older commit supersedes" '            if head == sha or descends(head):' '            if True:'
  mutant "an older run supersedes a newer one" 'int(run["id"]) > int(run_id)' 'int(run["id"]) != int(run_id)'
  mutant "a finished run supersedes" ' and run.get("status") != "completed"' ""
  mutant "a run of another branch supersedes" ' and run.get("head_branch") == branch' ""
  mutant "a dispatch supersedes a release" \
    'SUPERSEDING_EVENTS = {"release": ("push", "schedule"),' 'SUPERSEDING_EVENTS = {"release": ("push", "schedule", "workflow_dispatch"),'
  mutant "the daily refresh supersedes a release" \
    'if run.get("event") != "push" and run_title_action' 'if run.get("event") == "workflow_dispatch" and run_title_action'
  mutant "a comparison error stops the check" \
    '        except Exception as e:  # noqa: BLE001 - a run that cannot be shown to build past this one does not count' \
    '        except KeyError as e:  # noqa: BLE001 - a run that cannot be shown to build past this one does not count'
  mutant "superseded fails closed on an API error" \
    '    except Exception as e:  # noqa: BLE001 - failing open: a run that cannot tell builds' \
    '    except KeyError as e:  # noqa: BLE001 - failing open: a run that cannot tell builds'
  mutant "the oldest of several newer runs named" 'key=lambda x: -int(x.get("id", 0))' 'key=lambda x: int(x.get("id", 0))'
  # a dispatch with force or rollback is never superseded; a verify only by a dispatch titled "nix-release verify"
  mutant "a force or rollback dispatch may be superseded" '    if intent:' '    if False:'
  mutant "superseded ignores this run's rollback" \
    'intent=a.force == "true" or a.rollback == "true")' 'intent=a.force == "true")'
  mutant "a verify superseded by any newer dispatch" \
    '        if run.get("event") != "push" and run_title_action(run.get("display_title")) != action:' \
    '        if False:'
  mutant "a dispatch with force taken for a plain one" \
    '    return m.group(1) if m and not m.group(2) and not m.group(3) else None' '    return m.group(1) if m else None'
  # a fetched NAR is never written past the signed NarSize
  mutant "a decompressed NAR written past its signed size" \
    'copy_capped(d.stdout, f, size, f"{comp} -d of {url}")' 'copy_capped(d.stdout, f, None, f"{comp} -d of {url}")'
  mutant "an uncompressed NAR downloaded without a limit" 'size if comp == "none" else' 'None if comp == "none" else'
  mutant "a download written past its limit" \
    '            raise Refused(f"{what}: more than the {limit} bytes expected")' '            pass'
  # the notes a release carries: words never stop a release, and stay small
  mutant "the site being down stops the notes" \
    '        log(f"notes: the site'"'"'s list of releases: {type(e).__name__}: {e}")' '        raise'
  mutant "the notes carry releases without a bound" \
    'or not known[i].get("maintenance")][:NOTES_MAX]' 'or not known[i].get("maintenance")]'
  mutant "the newest notes are never read again" 'if rid in known and n >= NOTES_REFRESH:' 'if rid in known:'
  mutant "a release note of none is shown" 'in ("", "none", "n/a")' 'in ("",)'
  mutant "control: the tool unchanged (last)" 'def ' 'def ' survived
  wait
  [ "$nmut" -gt 100 ] || { echo "FAIL: only $nmut tool mutants ran"; exit 1; }
  for i in $(seq 1 "$nmut"); do
    name="$(cat "mutants/$i.name")"
    [ -f "mutants/$i.result" ] || { echo "FAIL: mutant '$name' has no verdict"; exit 1; }
    [ "$(cat "mutants/$i.result")" = "$(cat "mutants/$i.expect")" ] \
      || { echo "FAIL: mutant '$name' $(cat "mutants/$i.result"), expected $(cat "mutants/$i.expect")"; exit 1; }
    echo "$(cat "mutants/$i.result"): $name"
  done

  echo "== no package takes all of files/ as its source (each edit there would be a new system, and a release)"
  whole() { grep -rnE '\$\{(files|(\.\./)+files)\}' "$@" | grep -vE '^[^:]+:[0-9]+: *#'; }
  if whole ${../modules} ${../pkgs}; then echo "FAIL: name the file, \''${files + \"/path\"}"; exit 1; fi
  printf '%s\n' 'x: cp ''${files}/a $out' > whole.nix
  whole whole.nix /dev/null > /dev/null || { echo "FAIL: the search finds no whole tree"; exit 1; }

  echo "== the workflow's security shape"
  cp -r ${workflows} wf
  chmod -R u+w wf
  python3 rel/check_workflow.py wf/nix-release.yml
  wmutant() {
    local name="$1" old="$2" new="$3"
    OLD="$old" NEW="$new" python3 -c '
import os, sys
s = open("wf/nix-release.yml").read()
if os.environ["OLD"] not in s:
    sys.exit("pattern not found")
open("mut.yml", "w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))' \
      || { echo "FAIL: workflow mutant $name: pattern not found"; exit 1; }
    cp mut.yml wf-mut-nix-release.yml
    if python3 rel/check_workflow.py wf-mut-nix-release.yml >/dev/null; then
      echo "FAIL: workflow mutant '$name' passed the check"; exit 1
    fi
    echo "killed: $name"
  }
  wmutant "action pinned by tag" "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683" "actions/checkout@v4"
  wmutant "the release staged at the VM tests' fast level" \
    'stage --closure "$t/closure.json" --split "$t/split.json" --out "$t/artifact"' \
    'stage --closure "$t/closure.json" --split "$t/split.json" --out "$t/artifact" --test-stage-level 3'
  wmutant "a release without its catalogue apps" \
    'for c in "$t"/catalogue/*; do args+=(--catalogue-out "$(readlink -f "$c")"); done' ""
  wmutant "the catalogue never built" '-L --out-link "$RUNNER_TEMP/catalogue" .#rime-release-catalogue' '-L .#rime-release-plan'
  wmutant "no release-plan check" ".#checks.x86_64-linux.release-plan" ".#checks.x86_64-linux.release-unit"
  wmutant "rimed built under the user-namespace restriction" \
    "run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" "run: echo the restriction stays"
  wmutant "the user-namespace sysctl allowed to fail" \
    "run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0" "run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true"
  wmutant "the user-namespace sysctl behind an if:" \
    "      - name: Allow user namespaces (bubblewrap in rimed's tests)
        run:" "      - name: Allow user namespaces (bubblewrap in rimed's tests)
        if: runner.debug == '1'
        run:"
  wmutant "publish on a self-hosted runner" \
    "    environment: nix-release
    permissions:" "    runs-on: [self-hosted, katana]
    environment: nix-release
    permissions:"
  wmutant "signer outside the environment" "    environment: nix-release
" ""
  wmutant "the kernel signer called off main" \
    "!cancelled() && github.ref == 'refs/heads/main' && needs.changes.result == 'success'
      && needs.changes.outputs.action == 'release' && vars.RIME_NIX_KERNEL_HOST" \
    "!cancelled() && needs.changes.result == 'success'
      && needs.changes.outputs.action == 'release' && vars.RIME_NIX_KERNEL_HOST"
  # The patterns end in the job's runs-on/environment lines: the kernel-sign job's if: starts with the same text.
  wmutant "publish not restricted to main" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'" \
    "if: always() && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'"
  # Each of the next four changes one guard of publish's if: and keeps every other term (check_workflow.skip_safe).
  wmutant "publish skipped whenever kernel-sign is" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'" \
    "if: github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'"
  wmutant "publish with a quoted always()" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'" \
    "if: github.ref == 'refs/heads/main' && 'always()' != ''' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'"
  wmutant "publish runs after a failed assemble" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result != 'cancelled'"
  wmutant "publish reads assemble's outputs, not its result" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.result == 'success'" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.assemble.outputs.stage != '''"
  # "Restricted to main" is the exact term of a conjunction (check_workflow.main_only), not a substring: each of these
  # still holds the text github.ref == 'refs/heads/main', and each passed the substring rule.
  wmutant "the kernel signer called off main through an or" \
    "vars.RIME_NIX_KERNEL_HOST != '''" "vars.RIME_NIX_KERNEL_HOST != ''' || true"
  wmutant "publish off main through an or" \
    "needs.assemble.result == 'success'
    runs-on: ubuntu-24.04
    environment: nix-release" \
    "needs.assemble.result == 'success' || github.event_name == 'push'
    runs-on: ubuntu-24.04
    environment: nix-release"
  wmutant "the refresh signer off main through an or" \
    "github.ref == 'refs/heads/main'
      && needs.changes.outputs.action == 'refresh'" \
    "github.ref == 'refs/heads/main' || true
      && needs.changes.outputs.action == 'refresh'"
  # The same restriction written without spaces or with the operands swapped is still main-only: refusing it was a
  # false refusal (wave 4 integration). Each rewrite must PASS; the exact-text checker before the fix refused both.
  waccept() {
    local name="$1" old="$2" new="$3"
    OLD="$old" NEW="$new" python3 -c '
import os, sys
s = open("wf/nix-release.yml").read()
if os.environ["OLD"] not in s:
    sys.exit("pattern not found")
open("acc.yml", "w").write(s.replace(os.environ["OLD"], os.environ["NEW"]))' \
      || { echo "FAIL: workflow rewrite $name: pattern not found"; exit 1; }
    cp acc.yml wf-acc-nix-release.yml
    python3 rel/check_workflow.py wf-acc-nix-release.yml >/dev/null \
      || { echo "FAIL: workflow rewrite '$name' (still main-only) was refused"; exit 1; }
    echo "accepted: $name"
  }
  waccept "main written without spaces" "if: github.ref == 'refs/heads/main' &&" "if: github.ref=='refs/heads/main' &&"
  waccept "main with the operands swapped" "if: github.ref == 'refs/heads/main' &&" "if: github.event_name != 'pull_request' && 'refs/heads/main' == github.ref &&"
  wmutant "an input expanded into a script" '          case "$CHANNEL" in' '          echo "''${{ inputs.reason }}"
          case "$CHANNEL" in'
  # Concurrency (check_workflow.concurrency_problems, job_concurrency_problems). The expressions hold single quotes
  # and GitHub expressions, so they are built in single quotes.
  # a release that runs is kept (check_workflow.release_kept_problems)
  wmutant "a push that does not wait for the release that runs" \
    "&& 'nix-release-run-main'" "&& format('nix-release-run-{0}', github.run_id)"
  wmutant "a push cancels the running release's base job" "-base', inputs.action || 'release', github.ref) }}
      cancel-in-progress: \''${{ github.ref != 'refs/heads/main' || github.event_name == 'workflow_dispatch' }}" "-base', inputs.action || 'release', github.ref) }}
      cancel-in-progress: true"
  wmutant "a push cancels the running release's legs" "github.ref, matrix.leg) }}
      cancel-in-progress: \''${{ github.ref != 'refs/heads/main' || github.event_name == 'workflow_dispatch' }}" "github.ref, matrix.leg) }}
      cancel-in-progress: true"
  wmutant "every push waits, not only the newest" "    || format('nix-release-build-{0}', github.ref) }}
" "    || format('nix-release-build-{0}', github.ref) }}
  queue: max
"
  # the daily pickup is a release like a push's; the daily refresh waits for none, supersedes none, builds nothing
  wmutant "the daily pickup beside a push's release" \
    "github.event_name != 'workflow_dispatch'
    && github.event.schedule != '23 2 * * *') &&" "github.event_name == 'push') &&"
  wmutant "the daily pickup cancels the running release's base job" "-base', inputs.action || 'release', github.ref) }}
      cancel-in-progress: \''${{ github.ref != 'refs/heads/main' || github.event_name == 'workflow_dispatch' }}" "-base', inputs.action || 'release', github.ref) }}
      cancel-in-progress: \''${{ github.ref != 'refs/heads/main' || github.event_name != 'push' }}"
  wmutant "the daily refresh waits for the running release" \
    "
    && github.event.schedule != '23 2 * * *') &&" ") &&"
  wmutant "the daily refresh titled a release (it would supersede one)" \
    "github.event.schedule == '23 2 * * *' && 'refresh' || inputs.action" "inputs.action"
  wmutant "the daily refresh builds a release" '          [ "$SCHEDULE" = "23 2 * * *" ] && action=refresh
' ""
  wmutant "a refresh cron the expressions do not know" '- cron: "23 2 * * *"' '- cron: "24 2 * * *"'
  wmutant "no daily pickup" '    - cron: "53 2 * * *"
' ""
  wmutant "the channel document never refreshed" \
    "      && needs.changes.outputs.action == 'refresh'" "      && needs.changes.outputs.action == 'promote'"
  wmutant "a dispatch on main serialized as a whole" \
    "&& format('nix-release-run-{0}', github.run_id)" "&& 'nix-release-run-main'"
  wmutant "a run on main cancelled as a whole (its publish with it)" \
    'github.ref != '"'"'refs/heads/main'"'"' && !(' 'true || !('
  wmutant "a superseded dry run not cancelled" \
    'github.ref != '"'"'refs/heads/main'"'"' && !(' 'false && !('
  wmutant "one dry-run group for every ref" "|| format('nix-release-build-{0}', github.ref)" "|| 'nix-release-build-x'"
  wmutant "a waiting publish replaced by the next" "      group: nix-release-publish
      cancel-in-progress: false
      queue: max" "      group: nix-release-publish
      cancel-in-progress: false"
  wmutant "publish cancelled by the next" "      group: nix-release-publish
      cancel-in-progress: false" "      group: nix-release-publish
      cancel-in-progress: true"
  wmutant "publish in a group other than the writers'" "      group: nix-release-publish
" "      group: nix-release-publish-of-this-run
"
  wmutant "the payload in no group" "      group: nix-release-payload
      cancel-in-progress: false
      queue: max
" ""
  wmutant "a leg's group without its variant (the legs cancel each other)" \
    "-variant-{2}', inputs.action || 'release', github.ref, matrix.leg)" "-variant', inputs.action || 'release', github.ref)"
  wmutant "a verify cancels a release's build" "-base', inputs.action || 'release', github.ref)" "-base', 'release', github.ref)"
  wmutant "an older dispatch's assemble left running" "-assemble', inputs.action || 'release', github.ref) }}
      cancel-in-progress: \''${{ github.ref != 'refs/heads/main' || github.event_name == 'workflow_dispatch' }}" "-assemble', inputs.action || 'release', github.ref) }}
      cancel-in-progress: false"
  wmutant "a build job that ignores its cancellation (always())" \
    "      !cancelled() && needs.changes.result == 'success' && needs.variants.result == 'success'
      && needs.base.result" "      always() && needs.changes.result == 'success' && needs.variants.result == 'success'
      && needs.base.result"
  # nothing to release (rime-nix-release unchanged): only a release's legs stop, and only on the answer true of a job
  # that SUCCEEDED (check_workflow.unchanged_gate evaluates the legs' whole if:)
  wmutant "the legs built when there is nothing to release" \
    "github.repository)
      && needs.variants.outputs.superseded != 'true'
      && (needs.unchanged.result != 'success' || needs.unchanged.outputs.unchanged != 'true' || needs.changes.outputs.action != 'release')
" "github.repository)
      && needs.variants.outputs.superseded != 'true'
"
  # base, the evaluation shards, the two release check jobs and the shards' merge stop with them
  for job in base checks-eval checks-release checks-rimed checks; do
    JOB="$job" python3 -c '
import os
s = open("wf/nix-release.yml").read()
i = s.index("\n  " + os.environ["JOB"] + ":\n")
j = s.index("&& (needs.unchanged.result", i)
assert "\n    permissions:" not in s[i:j]
open("wf-mut-nix-release.yml", "w").write(s[:j] + s[s.index("\n", j) + 1:].lstrip())'
    if python3 rel/check_workflow.py wf-mut-nix-release.yml > job.txt 2>&1; then echo "FAIL: $job builds with nothing to release"; exit 1; fi
    grep -q "job $job: with unchanged success, answer .true., action release, the job runs" job.txt \
      || { echo "FAIL: $job refused for another reason"; cat job.txt; exit 1; }
    echo "killed: $job built when there is nothing to release"
  done
  wmutant "a failed nothing-to-release check stops the release" \
    "&& (needs.unchanged.result != 'success' || needs.unchanged" "&& needs.unchanged.result == 'success' && (needs.unchanged"
  wmutant "a cancelled nothing-to-release check stops the release" \
    "(needs.unchanged.result != 'success' ||" "(needs.unchanged.result == 'failure' ||"
  wmutant "a release skipped whenever the check could not answer" \
    "needs.unchanged.outputs.unchanged != 'true' ||" "needs.unchanged.outputs.unchanged == 'false' ||"
  wmutant "nothing to release with an older run still in flight" \
    "--runs \"\$t/runs.json\" --run-id \"\$GITHUB_RUN_ID\"" "--runs <(echo []) --run-id \"\$GITHUB_RUN_ID\""
  wmutant "a failed listing taken as no run in flight" \
    "--jq '.workflow_runs[] | {id, status, display_title}' || exit 1" "--jq '.workflow_runs[] | {id, status, display_title}'"
  wmutant "the runs in flight listed without their titles" "{id, status, display_title}" "{id, status}"
  wmutant "a verify that skips the legs" \
    "needs.unchanged.outputs.unchanged != 'true' || needs.changes.outputs.action != 'release')" \
    "needs.unchanged.outputs.unchanged != 'true')"
  # superseded (check_workflow.superseded_gate): every build job waits for the variants job's answer, and the answer
  # comes from one fail-open step, last before any group is entered
  wmutant "the base job enters its group before the superseded answer" \
    "      && needs.variants.result == 'success' && needs.variants.outputs.released != 'true'
      && needs.variants.outputs.superseded != 'true'
" "      && needs.variants.result == 'success' && needs.variants.outputs.released != 'true'
"
  wmutant "a leg enters its group before the superseded answer" \
    "github.repository)
      && needs.variants.outputs.superseded != 'true'
      && (needs.unchanged.result" "github.repository)
      && (needs.unchanged.result"
  wmutant "kernel-sign enters its group before the superseded answer" \
    "      && needs.variants.result == 'success' && needs.variants.outputs.superseded != 'true'
" "      && needs.variants.result == 'success'
"
  wmutant "assemble enters its group before the superseded answer" \
    "      && needs.changes.outputs.build == 'full'
      && needs.variants.outputs.superseded != 'true'
    permissions:" "      && needs.changes.outputs.build == 'full'
    permissions:"
  wmutant "a superseded run's build taken only on an answer false" \
    "needs.variants.outputs.superseded != 'true'" "needs.variants.outputs.superseded == 'false'"
  wmutant "the superseded check fails the run on an API error" \
    "if ! timeout 120 python3 nix/release/rime_nix_release.py superseded" \
    "timeout 120 python3 nix/release/rime_nix_release.py superseded"
  wmutant "the superseded check without a time limit" \
    "if ! timeout 120 python3 nix/release/rime_nix_release.py superseded" \
    "if ! python3 nix/release/rime_nix_release.py superseded"
  wmutant "the superseded check without this run's force and rollback" \
    '--force "$FORCE" --rollback "$ROLLBACK" \' '\'
  wmutant "the superseded check without the dispatch's force" \
    "          FORCE: \''${{ inputs.force }}
          ROLLBACK:" "          ROLLBACK:"
  # the run's title is how `superseded` tells a verify dispatch from a promote, and a dispatch with force
  wmutant "no run-name" \
    "run-name: >-" "x-run-name: >-"
  wmutant "a run title that does not say force" \
    "inputs.force && ' (force)' || ''',"  "''',"
  wmutant "the superseded check behind an if:" \
    "        id: superseded
" "        id: superseded
        if: github.event_name == 'push'
"
  wmutant "the superseded check without this run's ID" '--run-id "$GITHUB_RUN_ID" --branch' '--run-id 1 --branch'
  wmutant "the superseded check without actions: read" \
    "      actions: read
      contents: read
    timeout-minutes: 30" "      contents: read
    timeout-minutes: 30"
  wmutant "the superseded answer not passed on" \
    '      superseded: ''${{ steps.superseded.outputs.superseded }}' "      superseded: 'false'"
  wmutant "publish without enough disk only warns" '            echo "::error::only ''${avail} GB free in $RUNNER_TEMP; publishing the release artifact needs 8 GB"
            exit 1' '            echo "::warning::only ''${avail} GB free in $RUNNER_TEMP; publishing the release artifact needs 8 GB"'
  wmutant "the rollback override written in" '          if [ "$ROLLBACK" = true ]; then rb=(--allow-older-source); fi' '          rb=(--allow-older-source)'
  wmutant "publish without the histories" '            --os-history "$GITHUB_WORKSPACE" --shell-history "$t/rime-shell.git" "''${rb[@]}" \' '            "''${rb[@]}" \'
  wmutant "publish's checkout shallow" '          fetch-depth: 0
          filter: blob:none' '          filter: blob:none'
  wmutant "the rollback not from its input" '          ROLLBACK: ''${{ inputs.rollback }}' '          ROLLBACK: true'
  wmutant "a re-run repeats a rollback" \
    '          if [ "$ROLLBACK" = true ] && [ "$RUN_ATTEMPT" != 1 ]; then echo' '          if false; then echo'
  wmutant "the re-run refusal only in a comment" \
    '          if [ "$ROLLBACK" = true ] && [ "$RUN_ATTEMPT" != 1 ]; then echo' '          # if [ "$ROLLBACK" = true ] && [ "$RUN_ATTEMPT" != 1 ]; then echo'
  wmutant "the re-run refusal only warns" 'dispatch the rollback again"; exit 1; fi' 'dispatch the rollback again"; fi'
  wmutant "the run attempt not from GitHub" '          RUN_ATTEMPT: ''${{ github.run_attempt }}' '          RUN_ATTEMPT: 1'
  wmutant "a broken merged stage shipped without deltas" '              exit 1
            elif [ "$rc" -ne 0 ]; then' '            elif [ "$rc" -ne 0 ]; then'
  wmutant "a test variant published" '            --out "$t/out"' '            --allow-test-variants --out "$t/out"'
  wmutant "the stand-in's push hook in a workflow" '          RIME_CACHE_TOKEN: ''${{ secrets.RIME_CACHE_TOKEN }}' \
    '          RIME_CACHE_TOKEN: ''${{ secrets.RIME_CACHE_TOKEN }}
          RIME_TEST_BEFORE_PUSH: "true"'
  # the base job keeps its fork-PR guard here, so only the token can trip the check
  wmutant "the cache token on a self-hosted base job" '    runs-on: ubuntu-24.04
    if: >-
      !cancelled() && needs.changes.result' '    runs-on: [self-hosted, katana]
    env:
      LEAK: ''${{ secrets.RIME_CACHE_TOKEN }}
    if: >-
      !cancelled() && needs.changes.result'

  # the bridge payload job (RIME_BRIDGE_PAYLOAD_KEY): main only, in the environment, signed before the push against the
  # trusted key line, and the pulled-back copy checked
  # check_workflow.substitutes_published: each job building a release closure trusts Rime's cache from its Nix install,
  # at the cache's own priority, with fallback off and a reachability check. Each mutant changes one of those.
  wmutant "the build rebuilds what Rime's cache holds" \
    "max-jobs = auto\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$RIME_CACHE_GATE\" \"\$RIME_CACHE_PUBKEY\")" \
    "max-jobs = auto\n')"
  wmutant "the payload job rebuilds what Rime's cache holds" \
    "flakes\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$RIME_CACHE_GATE\" \"\$RIME_CACHE_PUBKEY\")" \
    "flakes\n')"
  wmutant "the build puts Rime's cache ahead of cache.nixos.org" \
    "max-jobs = auto\nextra-substituters = %s\n" "max-jobs = auto\nextra-substituters = %s?priority=30\n"
  wmutant "the build trusts Rime's cache only in a comment" \
    "max-jobs = auto\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$RIME_CACHE_GATE\" \"\$RIME_CACHE_PUBKEY\")" \
    "max-jobs = auto\n')
          # ./install --daemon --nix-extra-conf-file <(printf 'max-jobs = auto\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$RIME_CACHE_GATE\" \"\$RIME_CACHE_PUBKEY\")"
  wmutant "the build carries on without Rime's cache" \
    "curl -fsS --retry 5 \"\$CACHE_URL/nix-cache-info\" >/dev/null
" \
    "curl -fsS --retry 5 \"\$CACHE_URL/nix-cache-info\" >/dev/null || true
"
  wmutant "the payload job gives up on Rime's cache after Nix's default attempts" \
    "flakes\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n" \
    "flakes\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\n"
  wmutant "the build falls back to building when a download fails" \
    "max-jobs = auto\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\n" \
    "max-jobs = auto\nextra-substituters = %s\nextra-trusted-public-keys = %s\n"
  # check_workflow: the gate (nix/release/cache_gate.py) starts before Nix is installed, Nix trusts the gate (not Pages
  # directly), and every Nix command that may substitute runs under `cache_gate.py retry --ensure --`.
  wmutant "the build asks Pages directly (a 503 for a path it lacks fails the release)" \
    "download-attempts = 12\n' \"\$RIME_CACHE_GATE\" \"\$RIME_CACHE_PUBKEY\")" \
    "download-attempts = 12\n' \"\$CACHE_URL\" \"\$RIME_CACHE_PUBKEY\")"
  wmutant "the payload job asks Pages directly" \
    "flakes\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$RIME_CACHE_GATE\"" \
    "flakes\nextra-substituters = %s\nextra-trusted-public-keys = %s\nfallback = false\ndownload-attempts = 12\n' \"\$CACHE_URL\""
  wmutant "the build's Nix trusts a gate nobody started" \
    "      - name: Rime's cache gate (Nix asks Pages only about what the cache holds)
        run: python3 nix/release/cache_gate.py ensure
" ""
  wmutant "the payload job's Nix trusts a gate nobody started" \
    "# Rime's cache through the gate, as in the base job (see there).
      - name: Rime's cache gate (Nix asks Pages only about what the cache holds)
        run: python3 nix/release/cache_gate.py ensure
" "# Rime's cache through the gate, as in the base job (see there).
"
  wmutant "the gate allowed to fail" \
    "run: python3 nix/release/cache_gate.py ensure" "run: python3 nix/release/cache_gate.py ensure || true"
  wmutant "the gate behind an if:" \
    "      - name: Rime's cache gate (Nix asks Pages only about what the cache holds)
        run:" "      - name: Rime's cache gate (Nix asks Pages only about what the cache holds)
        if: runner.debug == '1'
        run:"
  wmutant "a leg's toplevels built outside the retry wrapper" \
    'python3 nix/release/cache_gate.py retry --ensure -- nix build "''${o[@]}" -L --keep-going --out-link "$t/toplevel"' \
    'nix build "''${o[@]}" -L --keep-going --out-link "$t/toplevel"'
  wmutant "the shared builds outside the retry wrapper" \
    'python3 nix/release/cache_gate.py retry --ensure -- nix build -L --no-link --print-out-paths "''${rime_release_shared[@]}"' \
    'nix build -L --no-link --print-out-paths "''${rime_release_shared[@]}"'
  # The matrix (check_workflow.matrix_shape): the variant set comes from the flake and nowhere else, every leg runs to
  # the end, and publish waits for the job that merged every leg and checked the set.
  wmutant "the base stage uploaded without the R14 check" \
    'args=(--root "$(readlink -f "$t/base-toplevel")" --plan "$t/plan")' 'args=(--root "$(readlink -f "$t/base-toplevel")")'
  wmutant "the daily run builds every leg of a released pair" \
    "&& needs.variants.result == 'success' && needs.variants.outputs.released != 'true'" "&& needs.variants.result == 'success'"
  wmutant "a push or a dispatch stops early" \
    "        if: github.event_name == 'schedule'
        env:
          OS_SHA" "        env:
          OS_SHA"
  wmutant "a hand-written matrix" \
    'matrix: ''${{ fromJSON(needs.variants.outputs.matrix) }}' 'matrix:
        variant: [plain, plain-gaming]'
  wmutant "a variant named in the workflow" 'name: build ''${{ matrix.title }}' 'name: build plain-gaming'
  wmutant "the first failing leg cancels the rest" "fail-fast: false" "fail-fast: true"
  wmutant "the legs take every hosted slot" "max-parallel: 32" "max-parallel: 40"
  wmutant "the legs leave under 8 slots" "max-parallel: 32" "max-parallel: 33"
  wmutant "the legs back in two waves" "max-parallel: 32" "max-parallel: 16"
  wmutant "no cap on the legs" "      max-parallel: 32
" ""
  wmutant "the variant set not read from the flake" \
    'nix eval --json .#legacyPackages.x86_64-linux.rime-release.names' "echo '[\"plain\"]'"
  wmutant "the legs not read from the flake" \
    'nix eval --json .#legacyPackages.x86_64-linux.rime-release.legs' "echo '{}'"
  wmutant "the merged stage never checked against the plan" \
    '"$t/tool/bin/rime-nix-release" check-stage --artifact "$t/artifact" --plan "$t/plan"' 'true'
  wmutant "assemble does not wait for every leg" \
    'needs: [changes, variants, base, variant, checks, checks-eval, checks-release, checks-rimed]' 'needs: [changes, variants, base, checks, checks-eval, checks-release, checks-rimed]'
  # The release checks (check_workflow.release_checks): every output evaluated in shards and merged, every check built,
  # and assemble waiting for each of those jobs to succeed.
  wmutant "an evaluation shard dropped from the matrix" 'shard: [1, 2, 3, 4, 5, 6, 7, 8]' 'shard: [1, 2, 3, 4, 5, 6, 8]'
  wmutant "the shard count written in" \
    '--shard ''${{ matrix.shard }}/''${{ strategy.job-total }}' '--shard ''${{ matrix.shard }}/8'
  wmutant "an evaluation shard allowed to fail" \
    "    timeout-minutes: 40
    strategy:" "    timeout-minutes: 40
    continue-on-error: true
    strategy:"
  wmutant "the evaluation behind an if:" \
    "      - name: Evaluate this shard's flake outputs, one process each
        env:" "      - name: Evaluate this shard's flake outputs, one process each
        if: runner.debug == '1'
        env:"
  wmutant "the shards never merged" \
    'RIME_EVAL_OUT="$RUNNER_TEMP/drvs.tsv" nix/ci/eval-each.sh --merge' 'RIME_EVAL_OUT="$RUNNER_TEMP/drvs.tsv" true'
  wmutant "the merge allowed to fail" \
    "      - name: Every flake output evaluated exactly once, all OK (merge the shards)
        if: needs.changes.outputs.build == 'full'" "      - name: Every flake output evaluated exactly once, all OK (merge the shards)
        if: needs.changes.outputs.build == 'full'
        continue-on-error: true"
  wmutant "the merge before the shards" \
    'needs: [changes, kernel-sign, variants, unchanged, checks-eval, checks-release, checks-rimed]' \
    'needs: [changes, kernel-sign, variants, unchanged, checks-release, checks-rimed]'
  wmutant "rimed's cargo test never run" '.#checks.x86_64-linux.rimed-cargo-test' '.#rimed'
  wmutant "release-unit behind an if:" \
    "      - name: release-unit and release-plan
        env:" "      - name: release-unit and release-plan
        if: runner.debug == '1'
        env:"
  wmutant "assemble does not wait for the evaluation shards" \
    'needs: [changes, variants, base, variant, checks, checks-eval, checks-release, checks-rimed]' 'needs: [changes, variants, base, variant, checks, checks-release, checks-rimed]'
  wmutant "assemble does not wait for rimed's cargo test" \
    'needs: [changes, variants, base, variant, checks, checks-eval, checks-release, checks-rimed]' 'needs: [changes, variants, base, variant, checks, checks-eval, checks-release]'
  wmutant "assemble runs after a skipped shard" \
    "&& needs.checks-eval.result == 'success' && needs.checks-release.result == 'success'" \
    "&& (needs.checks-eval.result == 'success' || needs.checks-eval.result == 'skipped') && needs.checks-release.result == 'success'"
  wmutant "assemble runs after a failed release-unit" \
    "&& needs.checks-eval.result == 'success' && needs.checks-release.result == 'success'" \
    "&& needs.checks-eval.result == 'success' && needs.checks-release.result != 'cancelled'"
  wmutant "a self-hosted leg without the fork-PR guard" \
    "    runs-on: ubuntu-24.04
    if: >-
      !cancelled() && needs.changes.result == 'success' && needs.variants.result == 'success'
      && needs.base.result == 'success' && needs.changes.outputs.build == 'full'
      && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)" \
    "    runs-on: [self-hosted, katana]
    if: >-
      !cancelled() && needs.changes.result == 'success' && needs.variants.result == 'success'
      && needs.base.result == 'success' && needs.changes.outputs.build == 'full'"
  wmutant "a leg builds rimed under the user-namespace restriction" \
    "      - name: Allow user namespaces (rimed's tests, when a leg builds it)
        run: sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
" ""
  wmutant "a leg's Nix trusts a gate nobody started" \
    "      - name: Rime's cache gate for this leg
        run: python3 nix/release/cache_gate.py ensure
" ""
  wmutant "the dry run outside the retry wrapper" \
    'python3 nix/release/cache_gate.py retry --ensure -- nix build --dry-run' 'nix build --dry-run'
  wmutant "publish checks against the base job's plan" \
    '          nix build "''${o[@]}" --out-link "$RUNNER_TEMP/plan" .#rime-release-plan
' '          gh run download "$GITHUB_RUN_ID" -n plan -D "$RUNNER_TEMP"
'
  wmutant "publish downloads the base job's plan too" \
    '      - name: Build the release tool and the plan from this checkout' \
    '      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          name: nix-release-plan-x
      - name: Build the release tool and the plan from this checkout'
  wmutant "the payload of any variant whose name starts with plain" \
    'nixos-system-rime-plain-[0-9] ]]' 'nixos-system-rime-plain- ]]'
  wmutant "the base stage uploaded without overwrite (a rerun dies on the existing name)" \
    '          name: nix-release-base-''${{ needs.changes.outputs.os }}-''${{ needs.changes.outputs.shell }}
          path: ''${{ runner.temp }}/artifact
          retention-days: 3
          if-no-files-found: error
          overwrite: true
' '          name: nix-release-base-''${{ needs.changes.outputs.os }}-''${{ needs.changes.outputs.shell }}
          path: ''${{ runner.temp }}/artifact
          retention-days: 3
          if-no-files-found: error
'
  wmutant "the base job's plan never uploaded (assemble downloads an artifact no job makes)" \
    '      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: nix-release-plan-''${{ needs.changes.outputs.os }}-''${{ needs.changes.outputs.shell }}
          path: ''${{ runner.temp }}/plan-artifact/plan.json
          retention-days: 3
          if-no-files-found: error
          overwrite: true
' ""
  wmutant "the payload toplevel realised before its check" \
    '          [[ "$top" =~ ^/nix/store/[0-9a-z]{32}-nixos-system-rime-plain-[0-9] ]] || { echo "::error::not the plain toplevel ($top)"; exit 1; }
' ""
  wmutant "the payload toplevel realised outside the retry wrapper" \
    'python3 nix/release/cache_gate.py retry --ensure -- nix-store --realise "$top"' 'nix-store --realise "$top"'
  wmutant "a retry that does not restart the gate" \
    'retry --ensure -- nix build --inputs-from .' 'retry -- nix build --inputs-from .'
  wmutant "the gate on a public address" \
    "RIME_CACHE_GATE: http://127.0.0.1:37515" "RIME_CACHE_GATE: https://cache.rimeos.com"
  wmutant "the payload job off main" \
    "if: always() && github.ref == 'refs/heads/main' && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.publish.result == 'success'" \
    "if: always() && needs.changes.result == 'success' && needs.changes.outputs.action == 'release' && needs.publish.result == 'success'"
  wmutant "the payload key outside the environment" \
    "    environment: nix-release
    permissions:
      contents: read
      packages: write
    timeout-minutes: 180" \
    "    permissions:
      contents: read
      packages: write
    timeout-minutes: 180"
  wmutant "the payload pushed unsigned" \
    '"$RUNNER_TEMP/tools/bin/rime-bridge-payload-release" files/system/trust/nixos-bridge-payload.pub "$RUNNER_TEMP/payload"' 'true'
  wmutant "the payload signed against another key line" \
    'rime-bridge-payload-release" files/system/trust/nixos-bridge-payload.pub "$RUNNER_TEMP/payload"' \
    'rime-bridge-payload-release" "$RUNNER_TEMP/any.pub" "$RUNNER_TEMP/payload"'
  wmutant "the pulled-back payload not checked" \
    '"$t/tools/bin/rime-bridge-payload-release" --verify files/system/trust/nixos-bridge-payload.pub "$t/back"' 'true'
  # a build job whose group is not a string (here a number) is a finding of the checker, not a traceback
  OLD="      group: \''${{ format('nix-release-{0}-{1}-base', inputs.action || 'release', github.ref) }}" NEW="      group: 5" python3 -c '
import os
s = open("wf/nix-release.yml").read()
assert os.environ["OLD"] in s
open("wf-mut-nix-release.yml", "w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))'
  if python3 rel/check_workflow.py wf-mut-nix-release.yml > group.txt 2>&1; then echo "FAIL: a numeric group passed"; exit 1; fi
  grep -F "job base: a build job must be in a group of its own action" group.txt >/dev/null \
    || { echo "FAIL: a numeric group was not a finding:"; cat group.txt; exit 1; }
  echo "killed (as a finding): a build job's group that is not a string"

  echo "== off main, a push is a dry-run proof in the checks job (the step's own script, nix and git stubbed)"
  python3 - wf/nix-release.yml > dry.sh <<'PY'
import sys, yaml
wf = yaml.safe_load(open(sys.argv[1]))
jobs = wf["jobs"]
steps = jobs["checks"]["steps"]
dry = [s for s in steps if s.get("if") == "needs.changes.outputs.build == 'dry-run'"]
assert len(dry) == 1, "one dry-run step"
# every step that builds, stages, uploads or frees disk for that runs only on main (build=full)
for s in steps:
    text = s.get("run", "") + s.get("uses", "")
    if any(k in text for k in ("--out-link", "rime-nix-release\" closure", "upload-artifact", "/usr/share/dotnet")):
        assert s.get("if") == "needs.changes.outputs.build == 'full'", f"step {s.get('name') or s.get('uses')} is not main-only"
what = jobs["changes"]["steps"][0]["run"]
assert "build=dry-run\n" in what and '[ "$REF" = refs/heads/main ] && build=full' in what, "build=full on main only"
assert '[ "$action" = verify ] && build=full' in what and "refresh|promote) build=none" in what, "verify builds; refresh does not"
# every job that builds or stages runs only when build=full (main, or a verify dispatch)
for j in ("variants", "base", "variant", "checks-eval", "checks-release", "checks-rimed", "assemble"):
    assert "needs.changes.outputs.build == 'full'" in jobs[j]["if"], f"job {j} is not build=full only"
# publish and payload need main and action release: a verify dispatch publishes nothing
for j in ("publish", "payload"):
    assert "github.ref == 'refs/heads/main'" in jobs[j]["if"] and "needs.changes.outputs.action == 'release'" in jobs[j]["if"], j
print(dry[0]["run"])
PY
  mkdir -p stub rt
  cat > stub/nix <<'SH'
#!${pkgs.bash}/bin/bash
echo "nix $*" >> "$LOG"
case "$1" in
  eval) if [ "$PWD" = "$RUNNER_TEMP/before" ]; then echo -n "$WAS"; else echo -n "$NOW"; fi ;;
  build) [[ " $* " == *" --dry-run "* ]] || { echo "a real build in a dry run: $*" >&2; exit 9; }; echo "these 2 derivations will be built:" ;;
esac
SH
  cat > stub/git <<'SH'
#!${pkgs.bash}/bin/bash
echo "git $*" >> "$LOG"
case "$1" in worktree) mkdir -p "$RUNNER_TEMP/before" ;; esac
SH
  # the step builds under nix/release/cache_gate.py retry (stubbed: logs, then runs the command after --)
  mkdir -p nix/release
  cat > nix/release/cache_gate.py <<'PY'
import os, sys
a = sys.argv[1:]
i = a.index("--")
open(os.environ["LOG"], "a").write("cache_gate " + " ".join(a[:i]) + "\n")
os.execvp(a[i + 1], a[i + 1:])
PY
  # the step evaluates through nix/ci/eval-each.sh (one evaluator per attribute), relative to the checkout
  mkdir -p nix/ci
  cat > nix/ci/eval-each.sh <<'SH'
#!${pkgs.bash}/bin/bash
echo "eval-each $*" >> "$LOG"
SH
  chmod +x stub/nix stub/git nix/ci/eval-each.sh
  dryrun() { # $1 = case, $2 = BEFORE, $3 = was drv, $4 = now drv
    mkdir -p "rt/$1"
    env PATH=$PWD/stub:$PATH LOG=$PWD/dry-$1.log RUNNER_TEMP=$PWD/rt/$1 GITHUB_STEP_SUMMARY=$PWD/sum-$1.md \
      GITHUB_REPOSITORY=AndreNijman/rime-os SHELL_SHA=0123 BEFORE="$2" WAS="$3" NOW="$4" bash dry.sh > out-$1.txt
    touch dry-$1.log
    cat out-$1.txt
  }
  b=1111111111111111111111111111111111111111
  dryrun same $b /nix/store/a.drv /nix/store/a.drv
  grep -F "did not move" out-same.txt >/dev/null
  if grep -E "^(nix (build|flake)|eval-each)" dry-same.log; then echo "FAIL: toplevels unchanged, but it built or checked"; exit 1; fi
  dryrun moved $b /nix/store/a.drv /nix/store/b.drv
  grep -F -- "nix build --dry-run" dry-moved.log >/dev/null
  grep -Fx -- "cache_gate retry --ensure" dry-moved.log >/dev/null
  grep -F -- "eval-each . --override-input rime-shell" dry-moved.log >/dev/null
  grep -F "Dry run, nothing built or published" sum-moved.md >/dev/null
  dryrun new-branch 0000000000000000000000000000000000000000 /nix/store/a.drv /nix/store/a.drv
  grep -F -- "nix build --dry-run" dry-new-branch.log >/dev/null
  if grep -F "git fetch" dry-new-branch.log; then echo "FAIL: fetched the all-zero commit"; exit 1; fi
  dryrun dispatched "" /nix/store/a.drv /nix/store/a.drv
  grep -F -- "nix build --dry-run" dry-dispatched.log >/dev/null
  # mutant: no comparison, so an unchanged toplevel is dry-run anyway; the "same" case must catch it
  OLD='[ -n "$was" ] && [ "$was" = "$now" ]' NEW='false' python3 -c '
import os
s = open("dry.sh").read(); assert os.environ["OLD"] in s
open("dry.sh", "w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))'
  dryrun mut-same $b /nix/store/a.drv /nix/store/a.drv
  if grep -F "did not move" out-mut-same.txt >/dev/null; then echo "FAIL: the mutant did not change the outcome"; exit 1; fi
  grep -F -- "nix build --dry-run" dry-mut-same.log >/dev/null
  echo "killed: a dry run although the toplevels did not move"

  echo "== a rollback holds on a run's first attempt only (publish's own script, up to its secrets check)"
  python3 - wf/nix-release.yml > publish.sh <<'PY'
import sys, yaml
steps = yaml.safe_load(open(sys.argv[1]))["jobs"]["publish"]["steps"]
print(next(s for s in steps if s.get("id") == "publish")["run"])
PY
  attempt() { # $1 = ROLLBACK, $2 = RUN_ATTEMPT; CACHE_KEY empty, so a run past the guard stops at the secrets check
    env CACHE_KEY= RIME_CACHE_TOKEN= RUNNER_TEMP="$PWD/rt" ROLLBACK="$1" RUN_ATTEMPT="$2" bash publish.sh 2>&1 || true
  }
  attempt true 2 | grep -F "holds on a run's first attempt only (this is attempt 2)" >/dev/null
  if attempt true 2 | grep -F "is not set in the nix-release environment"; then echo "FAIL: a re-run went past the guard"; exit 1; fi
  attempt true 1 | grep -F "CACHE_KEY is not set in the nix-release environment" >/dev/null
  attempt false 3 | grep -F "CACHE_KEY is not set in the nix-release environment" >/dev/null
  attempt "" 2 | grep -F "CACHE_KEY is not set in the nix-release environment" >/dev/null
  echo "ok: rollback=true on attempt 2 is refused; attempt 1, or no rollback on any attempt, goes on"

  echo "== actionlint"
  mkdir -p repo/.github/workflows
  cp wf/*.yml repo/.github/workflows/
  # actionlint 1.7.12 (this nixpkgs) predates the concurrency key `queue` (GitHub: single or max), which the writer
  # jobs use so a waiting publish, refresh or promote is never replaced by the next. That one finding is ignored by
  # its exact text; check_workflow.py (job_concurrency_problems) is what holds queue: max on exactly those jobs.
  queue='unexpected key "queue" for "concurrency" section'
  if [ -e repo/.github/workflows/nix-kernel-sign.yml ]; then
    (cd repo && actionlint -shellcheck= -ignore "$queue" .github/workflows/nix-release.yml)
  else
    # nix-kernel-sign.yml is written by the kernel-signing worker (another branch). Until both are merged, the one
    # finding allowed is that its file is absent; anything else fails.
    echo "nix-kernel-sign.yml is not in this tree: ignoring only 'could not read reusable workflow file'"
    (cd repo && actionlint -shellcheck= -ignore "$queue" -ignore 'could not read reusable workflow file' .github/workflows/nix-release.yml)
  fi
  (cd repo && actionlint -ignore "$queue" .github/workflows/nix-release.yml 2>&1 | grep -E 'shellcheck' || true)

  echo "== shellcheck"
  shellcheck -s bash rel/standin.sh rel/crosscheck-rime-trust.sh rel/mint-test-signing.sh rel/free-disk.sh \
    rel/test-free-disk.sh

  echo "== free-disk.sh (stub sudo and rm on PATH: nothing is removed), and mutants the test must kill"
  bash rel/test-free-disk.sh rel/free-disk.sh
  fmutant() {
    local name="$1" old="$2" new="$3"
    OLD="$old" NEW="$new" python3 -c '
import os, sys
s = open("rel/free-disk.sh").read()
if os.environ["OLD"] not in s:
    sys.exit("pattern not found")
open("fd-mutant.sh", "w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))' \
      || { echo "FAIL: free-disk mutant $name: pattern not found"; exit 1; }
    if bash rel/test-free-disk.sh fd-mutant.sh >/dev/null 2>&1; then
      echo "FAIL: free-disk mutant '$name' survived"; exit 1
    fi
    echo "killed: $name"
  }
  fmutant "a failed removal passes" 'if [ "$rc" != 0 ]; then' 'if false; then'
  fmutant "start waits for the removal" '< /dev/null > "$state/log" 2>&1 &' '< /dev/null > "$state/log" 2>&1'
  fmutant "wait without a time limit" '[ $((SECONDS - t0)) -lt "$limit" ] ||' 'true ||'
  fmutant "a sudo that cannot run leaves no status" '|| rc=$?;' '|| exit;'

  echo "== the release plan for the real variants"
  python3 - "$plan" <<'PY'
import json, re, sys
plan = json.load(open(sys.argv[1]))
# The generic installed system per feature set (nix/release/variants.nix); checks.release-plan proves the set,
# the features each carries, and that none carries a test account.
assert "plain" in plan["variants"], sorted(plan["variants"])
for name, v in plan["variants"].items():
    assert re.match(r"^/nix/store/[0-9a-z]{32}-nixos-system-rime-" + re.escape(name) + "-", v["toplevel"]), v["toplevel"]
    assert v["publishable"] is True, f"{name}: the generic installed system is publishable"
    for slug in ("shell", "rime-daemon", "rime-tools", "compositor", "shell-runtime", "systemd", "libraries", "kernel"):
        assert v["components"].get(slug), f"{name}: component {slug} is empty"
assert plan["catalogue"], "the plan names no catalogue builds"
print("plan ok:", sorted(plan["variants"]), sorted(c["name"] for c in plan["catalogue"]))
PY

  touch $out
''
