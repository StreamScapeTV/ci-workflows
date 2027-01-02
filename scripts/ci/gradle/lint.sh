#!/usr/bin/env bash
# Gradle lint (Android: lintDebug).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../java.sh"
test -d app || exec ./gradlew check -x test  # no Android lint, so no report
. "$(dirname "$0")/../report-common.sh"
run_tool ./gradlew lintDebug
report_found android-lint android-lint . -path '*/build/reports/lint-results*.xml' -newer "${report_dir}/started"
exit "${tool_code}"
