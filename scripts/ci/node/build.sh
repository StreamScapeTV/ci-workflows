#!/usr/bin/env bash
# Node build.
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to build"; exit 78; }
npm ci --no-audit --no-fund
npm run build
