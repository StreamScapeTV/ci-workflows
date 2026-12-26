#!/usr/bin/env bash
# The unit test task of a Gradle app, for ../gradle/test.sh: in a release the release variant's tests, which use the classes
# of the release build; a project without that task (release unit tests off) runs the debug ones (NS-51.8).
set -euo pipefail
task=testDebugUnitTest
release="$(python3 "$(dirname "$0")/../release_artifact.py" wanted)"
if test -n "${release}"; then
  tasks="$(./gradlew tasks --all --quiet)"
  if grep -Eq '(^|:)testReleaseUnitTest( |$)' <<< "${tasks}"; then task=testReleaseUnitTest; fi
fi
echo "${task}"
