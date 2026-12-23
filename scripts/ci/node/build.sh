#!/usr/bin/env bash
# Node build.
set -euo pipefail
npm ci --no-audit --no-fund
npm run build
