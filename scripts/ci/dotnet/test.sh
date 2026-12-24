#!/usr/bin/env bash
# .NET tests (dotnet test builds only what the tests need).
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
read -r -a selectors <<< "${CI_TEST_SELECTORS:-}"
read_results() {
  local files=() file
  while IFS= read -r file; do files+=("${file}"); done < <(find "${report_dir}" -name '*.trx')
  report trx ${files[@]+"${files[@]}"} --tool dotnet-test
}
if test "${#selectors[@]}" -eq 0; then
  # --logger is VSTest's: a solution on Microsoft.Testing.Platform refuses it
  if grep -qs 'Microsoft.Testing.Platform' global.json; then exec dotnet test -c Release; fi
  run_tool dotnet test -c Release --logger trx --results-directory "${report_dir}"
  read_results
  exit "${tool_code}"
fi
# One run per selector: dotnet test can exit 0 when a filter matches no test, so each run's results must hold one.
code=0
for selector in "${selectors[@]}"; do
  results="$(mktemp -d "${report_dir}/run.XXXXXX")"
  filter="$(printf '%s' "${selector}" | sed 's/[\\()&|=!~]/\\&/g')"
  run_tool dotnet test -c Release --filter "FullyQualifiedName~${filter}" --logger trx --results-directory "${results}"
  code="${tool_code}"
  if test "${code}" = 0 && ! grep -qs '<UnitTestResult ' "${results}"/*.trx; then echo "no test matches the selector: ${selector}" >&2; code=1; fi
  test "${code}" = 0 || break
done
read_results
exit "${code}"
