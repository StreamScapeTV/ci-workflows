#!/usr/bin/env bash
# Xcode UI tests of the test plan CI_TEST_PLAN: build-for-testing once, then test-without-building.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
xcode_setup
xcode_enter
s="$(xcode_scheme)"; d="$(xcode_destination)"
run_tool xcodebuild_run build-for-testing -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
test "${tool_code}" != 0 || run_tool xcodebuild_run test-without-building -resultBundlePath "${report_dir}/test.xcresult" -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd"
report xcresult "${report_dir}"/*.xcresult --tool xcodebuild
exit "${tool_code}"
