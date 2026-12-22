#!/usr/bin/env bash
# Node tests.
set -euo pipefail
npm ci --no-audit --no-fund
npm test
