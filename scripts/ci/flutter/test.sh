#!/usr/bin/env bash
# Flutter unit and widget tests on the Dart VM (no app build).
# shellcheck disable=SC2154  # report_to and report_program come from report-common.sh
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
# ci.yaml test.also (NS-50.15), not when single tests are named
test "${#selectors[@]}" != 0 || CI_REPORT_FILE="${report_to}" CI_REPORT_TOOL="${report_program}" bash "$(dirname "$0")/../test-also.sh"
