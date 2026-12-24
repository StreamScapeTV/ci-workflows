#!/usr/bin/env bash
# Gradle unit tests (the test tasks compile only what they need).
set -euo pipefail
if test -d app; then task="testDebugUnitTest"; else task="test"; fi
. "$(dirname "$0")/../report-common.sh"
results() { find . -path "*/build/test-results/${task}/*.xml" "$@"; }  # every module
results -delete  # of an earlier run
run_tool ./gradlew "${task}" ${CI_TEST_SELECTORS:+$(printf -- " --tests %s" ${CI_TEST_SELECTORS})}
files=()
while IFS= read -r file; do files+=("${file}"); done < <(results)
report junit ${files[@]+"${files[@]}"} --tool gradle
exit "${tool_code}"
