#!/usr/bin/env bash
# Xcode UI tests of the test plan CI_TEST_PLAN: build-for-testing once, then test-without-building.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
s="$(xcode_scheme)"; d="$(xcode_destination)"
xcodebuild build-for-testing -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
xcodebuild test-without-building -scheme "${s}" -testPlan "${CI_TEST_PLAN}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd"
