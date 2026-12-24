#!/usr/bin/env bash
# Swift package tests (swift test builds only what the tests need).
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
# Swift Testing writes its file beside the named one. XCTest writes one only with --parallel, which would change how the tests
# run, so XCTest failures are in the step's log, not in the report.
run_tool swift test --xunit-output "${report_dir}/swift.xml" ${CI_TEST_SELECTORS:+$(printf -- " --filter %s" ${CI_TEST_SELECTORS})}
reports=()
for file in "${report_dir}"/swift*.xml; do if test -f "${file}"; then reports+=("${file}"); fi; done
report junit ${reports[@]+"${reports[@]}"} --tool swift-test
exit "${tool_code}"
