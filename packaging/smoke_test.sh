#!/usr/bin/env bash
# Run one quarter with the packaged program only. Usage: smoke_test.sh <dist/ecl folder> [run options]
set -euo pipefail
ecl="$(cd "$1" && pwd)/ecl"
shift
work="$(mktemp -d)"
cd "$work"
"$ecl" --log-level ERROR init --folder example
"$ecl" --log-level ERROR synth --out in --loans 8000
"$ecl" --log-level ERROR run --config example/client.yaml --inputs in --report "$@"
run="$(ls runs)"
"$ecl" --log-level ERROR verify --run "$run"
"$ecl" --log-level ERROR signoff --run "$run" --reviewer "Smoke Test"
test -s "runs/$run/report/ecl_workings.xlsx"
echo "SMOKE TEST PASSED: $work/runs/$run"
