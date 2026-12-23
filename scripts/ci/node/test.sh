#!/usr/bin/env bash
# Node tests.
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to test"; exit 78; }
npm ci --no-audit --no-fund
npm test
