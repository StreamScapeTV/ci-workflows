#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
. "$(dirname "$0")/../report-common.sh"
s="$(xcode_scheme)"
case "${CI_PRODUCT_TARGET:-ios}" in ios) dest="generic/platform=iOS Simulator" ;; tvos) dest="generic/platform=tvOS Simulator" ;; *) dest="platform=macOS" ;; esac
run_tool xcodebuild build -resultBundlePath "${report_dir}/build.xcresult" -scheme "${s}" -destination "${dest}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
report xcresult "${report_dir}/build.xcresult" --tool xcodebuild
exit "${tool_code}"
