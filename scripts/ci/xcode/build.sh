#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned except for the iOS simulator in walk-lab. With ci.yaml xcode.build,
# one build per line of it; with xcode.packages, a Debug build also compiles the package tests the test stage runs.
# In a release it makes the signed archive instead, and no simulator build (release.sh build, NS-51.8).
set -euo pipefail
release="$(python3 "$(dirname "$0")/../release_artifact.py" wanted)"
test -z "${release}" || exec bash "$(dirname "$0")/release.sh" build
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
. "$(dirname "$0")/../xcode-stages.sh"
xcode_build_stage
