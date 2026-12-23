#!/usr/bin/env bash
# Node build. The install is shared with the lint and test of the same job (node-install.sh).
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to build"; exit 78; }
. "$(dirname "$0")/../node-install.sh"
ci_npm_install
npm run build
