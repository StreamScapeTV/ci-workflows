#!/usr/bin/env bash
# Xcode UI tests of the test plan CI_TEST_PLAN: build-for-testing once, then test-without-building.
set -euo pipefail
xcodebuild build-for-testing -scheme "${CI_SCHEME}" -testPlan "${CI_TEST_PLAN}" -destination "${CI_DESTINATION}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
xcodebuild test-without-building -scheme "${CI_SCHEME}" -testPlan "${CI_TEST_PLAN}" -destination "${CI_DESTINATION}" -derivedDataPath "${CI_OUT}/dd"
