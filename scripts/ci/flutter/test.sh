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
flutter_reported flutter test ${jobs:+"--concurrency=${jobs}"} ${selectors[0]+--} "${selectors[@]+"${selectors[@]}"}"
