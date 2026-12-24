#!/usr/bin/env bash
# .NET tests (dotnet test builds only what the tests need).
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
dotnet_test_reported "${selectors[@]+"${selectors[@]}"}"
