#!/usr/bin/env bash
# .NET tests (dotnet test builds only what the tests need).
set -euo pipefail
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
if test "${#selectors[@]}" -eq 0; then exec dotnet test -c Release; fi
# One run per selector: dotnet test can exit 0 when a filter matches no test, so each run's results must hold one.
for selector in "${selectors[@]}"; do
  results="$(mktemp -d)"
  filter="$(printf '%s' "${selector}" | sed 's/[\\()&|=!~]/\\&/g')"
  dotnet test -c Release --filter "FullyQualifiedName~${filter}" --logger trx --results-directory "${results}"
  grep -qs '<UnitTestResult ' "${results}"/*.trx || { echo "no test matches the selector: ${selector}" >&2; exit 1; }
done
