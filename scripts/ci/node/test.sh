#!/usr/bin/env bash
# Node tests. node_modules from the build of the same job is reused; run alone, the script installs it (node-install.sh). A `test`
# script that is one `node --test`, jest or vitest command also writes its report (NS-37.7).
set -euo pipefail
test -n "${CI_TEST_SELECTORS:-}" || test -f package.json || { echo "no package.json: nothing to test"; exit 78; }
. "$(dirname "$0")/../node-install.sh"; . "$(dirname "$0")/../report-common.sh"
ci_npm_install
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
node_test_reported "${selectors[@]+"${selectors[@]}"}"
