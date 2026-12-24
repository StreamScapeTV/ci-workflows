#!/usr/bin/env bash
# Gradle unit tests (the test tasks compile only what they need).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
if test -d app; then task="testDebugUnitTest"; else task="test"; fi
. "$(dirname "$0")/../report-common.sh"
find . -path "*/build/test-results/${task}/*.xml" -delete  # of an earlier run
run_tool ./gradlew "${task}" ${CI_TEST_SELECTORS:+$(printf -- " --tests %s" ${CI_TEST_SELECTORS})}
report_found junit gradle . -path "*/build/test-results/${task}/*.xml"  # every module
exit "${tool_code}"
