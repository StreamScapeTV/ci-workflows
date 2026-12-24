#!/usr/bin/env bash
# Flutter lint: the format, then the analyzer with every finding fatal (what `flutter analyze` fails for).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
flutter pub get
run_tool dart format --output=json --set-exit-if-changed . > "${report_dir}/format.json"
report dart-format "${report_dir}/format.json" --tool dart-format
test "${tool_code}" = 0 || exit "${tool_code}"
run_tool dart analyze --fatal-infos --format=json > "${report_dir}/analyze.json"
report dart-analyze "${report_dir}/analyze.json" --tool dart-analyze --strict
case "${tool_code}" in 0) ;; 1|2|3) exit 1 ;; *) cat "${report_dir}/analyze.json"; exit "${tool_code}" ;; esac  # 1, as flutter analyze
