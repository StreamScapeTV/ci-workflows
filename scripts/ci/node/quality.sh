#!/usr/bin/env bash
# Node quality (docs/convention-ci.md, "Quality stage"): the common analyzers, the project's own ESLint, knip,
# and dependency-cruiser when the project has a .dependency-cruiser config. ESLint skips the git-ignored paths
# (quality_ignored), knip skips them itself, dependency-cruiser reads the tracked files.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common typescript ecmascript
if command -v npm >/dev/null 2>&1 && test -f package.json; then npm ci --no-audit --no-fund; fi
quality_run_tracked eslint eslint-json "0 1" "" node_modules/.bin/eslint -- --format json @ignored:--ignore-pattern .
quality_run knip codeclimate "0" node_modules/.bin/knip -- --reporter codeclimate --no-exit-code
if config="$(quality_config .dependency-cruiser.js .dependency-cruiser.cjs .dependency-cruiser.mjs .dependency-cruiser.json)"; then
  quality_run_tracked dependency-cruiser depcruise-json any '*.js *.cjs *.mjs *.jsx *.ts *.cts *.mts *.tsx *.vue *.svelte' \
    node_modules/.bin/depcruise -- --config "${config}" --output-type json @files
fi
quality_finish
