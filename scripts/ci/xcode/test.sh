#!/usr/bin/env bash
# Xcode tests: build-for-testing once, then test-without-building on the destination of the request (xcode-common.sh). With
# ci.yaml xcode.packages the tests are those of the packages, on macOS, and the selectors are package paths.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
. "$(dirname "$0")/../xcode-stages.sh"
xcode_test_stage
