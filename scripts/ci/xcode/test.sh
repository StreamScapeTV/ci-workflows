#!/usr/bin/env bash
# Xcode tests: build-for-testing once, then test-without-building on the destination of the request (xcode-common.sh).
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
s="$(xcode_scheme)"; d="$(xcode_destination)"
xcodebuild build-for-testing -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
xcodebuild test-without-building -scheme "${s}" -destination "${d}" -derivedDataPath "${CI_OUT}/dd" ${CI_TEST_SELECTORS:+$(printf -- " -only-testing:%s" ${CI_TEST_SELECTORS})}
