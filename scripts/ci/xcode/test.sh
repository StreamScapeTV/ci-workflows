#!/usr/bin/env bash
# Xcode tests: build-for-testing once, then test-without-building on the destination of the request (xcode-common.sh).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
s="$(xcode_scheme)"; d="$(xcode_destination)"
run_tool xcodebuild build-for-testing -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
test "${tool_code}" != 0 || run_tool xcodebuild test-without-building -resultBundlePath "${report_dir}/test.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" ${CI_TEST_SELECTORS:+$(printf -- " -only-testing:%s" ${CI_TEST_SELECTORS})}
report xcresult "${report_dir}"/*.xcresult --tool xcodebuild
exit "${tool_code}"
