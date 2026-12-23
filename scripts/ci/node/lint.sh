#!/usr/bin/env bash
# Node lint.
set -euo pipefail
npm ci --no-audit --no-fund
npm run lint
