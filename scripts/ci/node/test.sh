#!/usr/bin/env bash
# Node tests. node_modules from the build of the same job is reused; run alone, the script installs it (node-install.sh).
set -euo pipefail
test -n "${CI_TEST_SELECTORS:-}" || test -f package.json || { echo "no package.json: nothing to test"; exit 78; }
. "$(dirname "$0")/../node-install.sh"
ci_npm_install
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
npm test ${selectors[0]+--} "${selectors[@]+"${selectors[@]}"}"
