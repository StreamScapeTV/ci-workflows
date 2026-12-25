#!/usr/bin/env bash
# Flutter unit and widget tests on the Dart VM (no app build).
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
flutter pub get
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
# package:test runs half as many test files at once as there are cores. A GitHub-hosted runner is the job's alone, so use
# all of them there, unless the project sets its own concurrency (the flag would override it).
jobs=""
if test "${RUNNER_ENVIRONMENT:-}" = github-hosted && ! grep -qs '^concurrency:' dart_test.yaml; then jobs="$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)"; fi
# in a subshell: a failed test ends the stage with its exit code, a passed one goes on
(flutter_reported flutter test ${jobs:+"--concurrency=${jobs}"} ${selectors[0]+--} "${selectors[@]+"${selectors[@]}"}")
# ci.yaml test.also (NS-50.15): the project's own script after the tests passed, not when single tests are named
test "${#selectors[@]}" = 0 || exit 0
also="$(python3 "$(dirname "$0")/../ci_yaml.py" get test.also)"
test -n "${also}" || exit 0
cd "$(git rev-parse --show-toplevel)"
echo "test.also: ${also}"
code=0
if test -x "${also}"; then "./${also}" || code=$?; else bash "./${also}" || code=$?; fi
test "${code}" = 0 || { echo "test.also (${also}) failed with exit ${code}" >&2; exit 1; }
