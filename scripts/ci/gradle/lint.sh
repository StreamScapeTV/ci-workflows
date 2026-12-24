#!/usr/bin/env bash
# Gradle lint (Android: lintDebug).
set -euo pipefail
test -d app || exec ./gradlew check -x test  # no Android lint, so no report
. "$(dirname "$0")/../report-common.sh"
reports() { find . -path '*/build/reports/lint-results*.xml' "$@"; }
reports -delete  # of an earlier run
run_tool ./gradlew lintDebug
files=()
while IFS= read -r file; do files+=("${file}"); done < <(reports)
report android-lint ${files[@]+"${files[@]}"} --tool android-lint
exit "${tool_code}"
