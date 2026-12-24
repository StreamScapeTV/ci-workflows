#!/usr/bin/env bash
# Android instrumented tests on the attached device or emulator.
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
results() { find . -path '*/build/outputs/androidTest-results/*.xml' "$@"; }
results -delete  # of an earlier run
run_tool ./gradlew connectedDebugAndroidTest
files=()
while IFS= read -r file; do files+=("${file}"); done < <(results)
report junit ${files[@]+"${files[@]}"} --tool gradle
exit "${tool_code}"
