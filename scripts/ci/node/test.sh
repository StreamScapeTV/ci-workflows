#!/usr/bin/env bash
# Node tests. node_modules from the build of the same job is reused; run alone, the script installs it (node-install.sh). A `test`
# script that is one `node --test`, jest or vitest command also writes its report (NS-37.7).
set -euo pipefail
test -n "${CI_TEST_SELECTORS:-}" || test -f package.json || { echo "no package.json: nothing to test"; exit 78; }
. "$(dirname "$0")/../node-install.sh"
. "$(dirname "$0")/../report-common.sh"
ci_npm_install
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
r="${report_dir}/test"
tool="$(python3 "$(dirname "$0")/../node_report_tool.py" test)"
extra=()
case "${tool}" in
  jest) extra=(--json "--outputFile=${r}" --testLocationInResults) ;;
  vitest) extra=(--reporter=default --reporter=json "--outputFile.json=${r}") ;;
  node)
    # the reporters go through NODE_OPTIONS, when this Node takes them there and the caller set none
    if [[ "${NODE_OPTIONS:-}" != *--test-reporter* ]] && node -e 'process.exit(["--test-reporter","--test-reporter-destination"].every((f)=>process.allowedNodeEnvironmentFlags.has(f))?0:1)'; then
      export NODE_OPTIONS="${NODE_OPTIONS:+${NODE_OPTIONS} }--test-reporter=spec --test-reporter-destination=stdout --test-reporter=junit --test-reporter-destination=${r}"
      tool=node-test
    else tool=""; fi ;;
  *) tool="" ;;
esac
args=(${extra[@]+"${extra[@]}"} ${selectors[@]+"${selectors[@]}"})
run_tool npm test ${args[0]+--} ${args[@]+"${args[@]}"}
case "${tool}" in
  jest|vitest) report jest "${r}" --tool "${tool}" ;;
  node-test) report junit "${r}" --tool node ;;
esac
exit "${tool_code}"
