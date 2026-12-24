#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
s="$(xcode_scheme)"
case "${CI_PRODUCT_TARGET:-ios}" in ios) dest="generic/platform=iOS Simulator" ;; tvos) dest="generic/platform=tvOS Simulator" ;; *) dest="platform=macOS" ;; esac
xcodebuild build -scheme "${s}" -destination "${dest}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
