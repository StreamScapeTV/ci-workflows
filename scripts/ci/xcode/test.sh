#!/usr/bin/env bash
# Xcode tests: build-for-testing once, then test-without-building on the destination of the request (xcode-common.sh). With
# ci.yaml xcode.packages the tests are those of the packages, on macOS, and the selectors are package paths.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh, xcode_tests from xcode-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
xcode_setup
if test -n "$(xcode_yaml get xcode.packages)"; then
  selected=()
  read -r -a selected <<< "${CI_TEST_SELECTORS:-}" || true
  xcode_packages_prepare "${selected[@]+"${selected[@]}"}"
  only=()
  while IFS= read -r target; do only+=("-only-testing:${target}"); done <<< "${xcode_tests}"
  xcode_packages_run build-for-testing "${report_dir}/build.xcresult"
  test "${tool_code}" != 0 || xcode_packages_run test-without-building "${report_dir}/test.xcresult" "${only[@]+"${only[@]}"}" -parallel-testing-enabled NO
else
  xcode_enter
  s="$(xcode_scheme)"; d="$(xcode_destination)"
  run_tool xcodebuild_run build-for-testing -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
  test "${tool_code}" != 0 || run_tool xcodebuild_run test-without-building -resultBundlePath "${report_dir}/test.xcresult" -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" ${CI_TEST_SELECTORS:+$(printf -- " -only-testing:%s" ${CI_TEST_SELECTORS})}
fi
report xcresult "${report_dir}"/*.xcresult --tool xcodebuild
exit "${tool_code}"
