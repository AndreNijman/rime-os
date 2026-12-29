#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-perf-bench.sh — tools/perf-bench tells a slowdown from noise.
#
#  1. Unit tests on known inputs, and simulated experiments with fixed seeds.
#  2. The committed fixtures replayed through the command people run.
#  3. Mutants: each breaks one promise of the analyser and must be caught.
#
#  Nothing here measures the machine it runs on. A shared runner's timings say
#  nothing about Rime (docs/performance-bench.md, "Feeding a regression gate").
#  Needs python3 only.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

command -v python3 >/dev/null || { echo "FATAL: python3 not found"; exit 2; }

failed=0
step() { # description, arguments for python3 -I
	echo "── $1"
	shift
	python3 -I "$@" || { echo "FAIL: $*"; failed=1; }
}
step "unit tests" tools/perf-bench/tests/test_perf_bench.py
step "fixtures" tools/perf-bench replay
step "mutants" tools/perf-bench/tests/mutants.py
[ "$failed" = 0 ] && echo "perf-bench: all passed"
exit "$failed"
