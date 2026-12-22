#!/usr/bin/env bash
# Gradle unit tests (the test tasks compile only what they need).
set -euo pipefail
if test -d app; then task="testDebugUnitTest"; else task="test"; fi
./gradlew "${task}" ${CI_TEST_SELECTORS:+$(printf -- " --tests %s" ${CI_TEST_SELECTORS})}
