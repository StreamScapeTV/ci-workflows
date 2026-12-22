#!/usr/bin/env bash
# Flutter quality (docs/convention-ci.md, "Quality stage"): the common analyzers, the Dart analyzer with the
# project's analysis_options.yaml (as flutter-analyze) and custom_lint when the project depends on it.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common dart
if command -v flutter >/dev/null 2>&1; then flutter pub get; fi
quality_run flutter-analyze dart-machine "0 1 2 3" dart -- analyze --format=machine .
if grep -qs '^ *custom_lint:' pubspec.yaml; then
  quality_run custom-lint custom-lint "0 1" dart -- run custom_lint .
fi
quality_finish
