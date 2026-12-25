#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned. With ci.yaml xcode.build,
# one build per line of it; with xcode.packages, a Debug build also compiles the package tests the test stage runs.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
. "$(dirname "$0")/../xcode-stages.sh"
xcode_build_stage
