#!/usr/bin/env bash
# Flutter quality (docs/convention-ci.md, "Quality stage"): the common analyzers, the Dart analyzer with the
# project's analysis_options.yaml (as flutter-analyze) and custom_lint when the project depends on it.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common dart
if command -v flutter >/dev/null 2>&1; then flutter pub get; fi
# dart analyze reads the top-level folders holding tracked Dart files (so the analysis_options.yaml excludes still
# apply) and the root pubspec.yaml; custom_lint takes no paths, its findings in untracked files are dropped at the end.
quality_run_tracked --tops flutter-analyze dart-machine "0 1 2 3" '*.dart pubspec.yaml analysis_options.yaml' dart -- \
  analyze --format=machine @files
if grep -qs '^ *custom_lint:' pubspec.yaml; then
  quality_run custom-lint custom-lint "0 1" dart -- run custom_lint .
fi
quality_finish
