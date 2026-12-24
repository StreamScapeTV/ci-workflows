#!/usr/bin/env bash
# Node lint. The install is shared with the build and test of the same job (node-install.sh). A `lint` script that is one eslint
# command also writes its report (NS-37.7).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
test -f package.json || { echo "no package.json: nothing to lint"; exit 78; }
. "$(dirname "$0")/../node-install.sh"; . "$(dirname "$0")/../report-common.sh"
ci_npm_install
if test "$(python3 "$(dirname "$0")/../node_report_tool.py" lint)" != eslint; then exec npm run lint; fi
reported eslint eslint "${report_dir}/eslint.json" npm run lint -- --format json --output-file "${report_dir}/eslint.json"
