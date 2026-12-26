#!/usr/bin/env bash
# Gradle unit tests (the test tasks compile only what they need). In a release the release variant's tests, which use the
# classes of the release build; a project without that task (release unit tests off) runs the debug ones (NS-51.8).
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
if test -d app; then
  task="testDebugUnitTest"
  release="$(python3 "$(dirname "$0")/../release_artifact.py" wanted)"
  if test -n "${release}"; then
    tasks="$(./gradlew tasks --all --quiet)"
    if grep -Eq '(^|:)testReleaseUnitTest( |$)' <<< "${tasks}"; then task="testReleaseUnitTest"; fi
  fi
else task="test"; fi
. "$(dirname "$0")/../report-common.sh"
run_tool ./gradlew "${task}" ${CI_TEST_SELECTORS:+$(printf -- " --tests %s" ${CI_TEST_SELECTORS})}
report_found junit gradle . -path "*/build/test-results/${task}/*.xml" -newer "${report_dir}/started"  # not deleted: Gradle would rerun all
exit "${tool_code}"
