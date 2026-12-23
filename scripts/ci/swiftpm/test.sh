#!/usr/bin/env bash
# Swift package tests (swift test builds only what the tests need).
set -euo pipefail
swift test ${CI_TEST_SELECTORS:+$(printf -- " --filter %s" ${CI_TEST_SELECTORS})}
