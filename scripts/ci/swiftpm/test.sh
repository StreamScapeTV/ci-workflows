#!/usr/bin/env bash
# Swift package tests (swift test builds only what the tests need).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
# a machine starts this script itself: ci.yaml is checked here (ci_pipeline_stage.sh does it on GitHub)
xcode_yaml check --kind swiftpm --stage test
# Swift Testing writes its file beside the named one. XCTest writes one only with --parallel, which would change how the tests
# run, so XCTest failures are in the step's log, not in the report.
run_tool swift test --xunit-output "${report_dir}/swift.xml" ${CI_TEST_SELECTORS:+$(printf -- " --filter %s" ${CI_TEST_SELECTORS})}
report_found junit swift-test "${report_dir}" -name 'swift*.xml'
exit "${tool_code}"
