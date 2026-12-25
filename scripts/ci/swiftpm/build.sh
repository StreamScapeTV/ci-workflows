#!/usr/bin/env bash
# Swift package build, after ci.yaml build.before.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
xcode_yaml check --kind swiftpm --stage build
xcode_hook build.before
swift build
