#!/usr/bin/env bash
# Node lint. The install is shared with the build and test of the same job (node-install.sh).
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to lint"; exit 78; }
. "$(dirname "$0")/../node-install.sh"
ci_npm_install
npm run lint
