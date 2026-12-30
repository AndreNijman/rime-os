#!/usr/bin/env bash
# check.sh: run the checks your change can affect, quickest first. `tools/check.sh --help` says how; the rules are in
# tools/check/check.py. It is for quick feedback: CI still runs everything.
exec python3 -B "$(dirname "$0")/check/check.py" "$@"
