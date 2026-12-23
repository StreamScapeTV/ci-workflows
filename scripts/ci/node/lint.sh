#!/usr/bin/env bash
# Node lint.
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to lint"; exit 78; }
npm ci --no-audit --no-fund
npm run lint
