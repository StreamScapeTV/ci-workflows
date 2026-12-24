#!/usr/bin/env bash
# Xcode UI tests of the test plan CI_TEST_PLAN: build-for-testing once, then test-without-building.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
. "$(dirname "$0")/../report-common.sh"
s="$(xcode_scheme)"; d="$(xcode_destination)"
run_tool xcodebuild build-for-testing -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
if test "${tool_code}" = 0; then
  run_tool xcodebuild test-without-building -resultBundlePath "${report_dir}/test.xcresult" -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd"
fi
bundles=("${report_dir}/build.xcresult")
if test -e "${report_dir}/test.xcresult"; then bundles+=("${report_dir}/test.xcresult"); fi
report xcresult "${bundles[@]}" --tool xcodebuild
exit "${tool_code}"
