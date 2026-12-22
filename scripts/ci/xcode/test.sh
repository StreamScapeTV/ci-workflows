#!/usr/bin/env bash
# Xcode tests: build-for-testing once, then test-without-building on CI_DESTINATION (e.g. platform=iOS Simulator,name=iPhone 16).
set -euo pipefail
xcodebuild build-for-testing -scheme "${CI_SCHEME}" -destination "${CI_DESTINATION}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO
xcodebuild test-without-building -scheme "${CI_SCHEME}" -destination "${CI_DESTINATION}" -derivedDataPath "${CI_OUT}/dd" ${CI_TEST_SELECTORS:+$(printf -- " -only-testing:%s" ${CI_TEST_SELECTORS})}
