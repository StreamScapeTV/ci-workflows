#!/usr/bin/env bash
# Android instrumented tests on the attached device or emulator.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
run_tool ./gradlew connectedDebugAndroidTest
report_found junit gradle . -path '*/build/outputs/androidTest-results/*.xml' -newer "${report_dir}/started"
exit "${tool_code}"
