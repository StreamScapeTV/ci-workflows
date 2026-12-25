#!/usr/bin/env bash
# Swift package build, after ci.yaml build.before.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
xcode_root="$(pwd)"
xcode_hook build.before
swift build
