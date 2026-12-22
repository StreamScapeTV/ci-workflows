#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned.
set -euo pipefail
case "${CI_PRODUCT_TARGET:-ios}" in ios) dest="generic/platform=iOS Simulator" ;; tvos) dest="generic/platform=tvOS Simulator" ;; *) dest="platform=macOS" ;; esac
xcodebuild build -scheme "${CI_SCHEME}" -destination "${dest}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO
