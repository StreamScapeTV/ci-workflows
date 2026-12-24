#!/usr/bin/env bash
# Swift lint (scripts/ci/swift-lint.sh).
set -euo pipefail
exec bash "$(dirname "${BASH_SOURCE[0]}")/../swift-lint.sh"
