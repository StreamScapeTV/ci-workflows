#!/usr/bin/env bash
# Sourced by the stage scripts whose tool has a report (Agent State NS-37.7). The report lines go to the file CI_REPORT_FILE
# names, else to the output. The variables are taken out of the environment here, so a test that runs such a script itself does
# not write into the report of its job. A script ends with the exit code of its tool, whatever the reading of the report gave.
#
# report_dir                                    a folder of this run for the tool's reports: nothing of an earlier run is in it
# run_tool <command...>                         run it; tool_code is its exit code
# report <arguments of report_lines.py>
# reported <format> <tool> <report> <command...>  run the command, read its report, exit with its code
# report_found <format> <tool> <find args...>   every file found is part of one report; none after a success is no error
report_to="${CI_REPORT_FILE:-}"
unset CI_REPORT_FILE CI_REPORT_TOOL
report_program="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/report_lines.py"
report_dir="$(mktemp -d)"
trap 'rm -rf -- "${report_dir:?}"' EXIT
: > "${report_dir}/started"  # a report older than this file is of an earlier run
# Git Bash on Windows: the tools and Python are native programs
if command -v cygpath > /dev/null 2>&1; then report_dir="$(cygpath -m "${report_dir}")"; fi
tool_code=0
run_tool() { tool_code=0; "$@" || tool_code=$?; }
report() { CI_REPORT_FILE="${report_to}" python3 "${report_program}" "$@" || echo "report: no report lines (the step's log has what the tool said)"; }

reported() {
  local format="$1" tool="$2" file="$3"
  shift 3
  run_tool "$@"
  report "${format}" "${file}" --tool "${tool}"
  exit "${tool_code}"
}

report_found() {
  local format="$1" tool="$2" file files=()
  shift 2
  while IFS= read -r file; do files+=("${file}"); done < <(find "$@")
  if test "${#files[@]}" = 0 && test "${tool_code}" = 0; then echo "no new ${tool} report: nothing was run anew"; return; fi
  report "${format}" ${files[@]+"${files[@]}"} --tool "${tool}"
}

# flutter_reported <flutter test command...>: the test with its file reporter, which goes before a `--`: all after it are tests
flutter_reported() {
  local command=() selected=() arg
  for arg in "$@"; do
    if test "${arg}" = -- || test "${#selected[@]}" -gt 0; then selected+=("${arg}"); else command+=("${arg}"); fi
  done
  reported flutter-test flutter-test "${report_dir}/test.jsonl" "${command[@]}" --file-reporter "json:${report_dir}/test.jsonl" ${selected[@]+"${selected[@]}"}
}

# node_test_reported <selector...>: `npm test`, with a report when the script is one command of a known tool
node_test_reported() {
  local r="${report_dir}/test" tool args=()
  tool="$(python3 "$(dirname "${report_program}")/node_report_tool.py" test)"
  case "${tool}" in
    jest) args=(--json "--outputFile=${r}" --testLocationInResults) ;;
    vitest) args=(--reporter=default --reporter=json "--outputFile.json=${r}") ;;
    node)
      # the reporters go through NODE_OPTIONS, when this Node takes them there and the caller set none
      if [[ "${NODE_OPTIONS:-}" != *--test-reporter* ]] && node -e 'process.exit(["--test-reporter","--test-reporter-destination"].every((f)=>process.allowedNodeEnvironmentFlags.has(f))?0:1)'; then
        local preload
        preload="$(dirname "${report_program}")/node_report_env.cjs"
        if command -v cygpath > /dev/null 2>&1; then preload="$(cygpath -m "${preload}")"; fi
        export CI_NODE_OPTIONS_BEFORE="${NODE_OPTIONS:-}"
        export NODE_OPTIONS="${NODE_OPTIONS:+${NODE_OPTIONS} }--require=\"${preload}\" --test-reporter=spec --test-reporter-destination=stdout --test-reporter=junit --test-reporter-destination=${r}"
        tool=node-test
      else tool=""; fi ;;
    *) tool="" ;;
  esac
  if test $# -gt 0; then args=(${args[@]+"${args[@]}"} "$@"); fi
  run_tool npm test ${args[0]+--} ${args[@]+"${args[@]}"}
  case "${tool}" in
    jest|vitest) report jest "${r}" --tool "${tool}" ;;
    node-test) report junit "${r}" --tool node ;;
  esac
  exit "${tool_code}"
}

# dotnet_build_reported: one SARIF log of the C# compiler per project and framework. It is set through the environment, so a
# project's own ErrorLog or targets file wins (and then there is no report of it).
dotnet_build_reported() {
  cat > "${report_dir}/errorlog.targets" <<XML
<Project>
  <PropertyGroup Condition="'\$(ErrorLog)' == ''">
    <ErrorLog>${report_dir}/\$(MSBuildProjectName)-\$(TargetFramework).sarif,version=2.1</ErrorLog>
  </PropertyGroup>
</Project>
XML
  run_tool env "CustomAfterMicrosoftCommonTargets=${report_dir}/errorlog.targets" dotnet build -c Release
  report_found sarif dotnet-build "${report_dir}" -name '*.sarif'
  exit "${tool_code}"
}

# dotnet_test_reported <selector...>: the whole suite, or one run per selector: dotnet test can exit 0 when a filter matches
# no test, so each run's results must hold one.
dotnet_test_reported() {
  local code=0 selector filter results
  # --logger is VSTest's: a solution on Microsoft.Testing.Platform refuses it
  if test $# -eq 0 && grep -qs 'Microsoft.Testing.Platform' global.json; then exec dotnet test -c Release; fi
  if test $# -eq 0; then
    run_tool dotnet test -c Release --logger trx --results-directory "${report_dir}"
    code="${tool_code}"
  fi
  for selector in "$@"; do
    results="$(mktemp -d "${report_dir}/run.XXXXXX")"
    filter="$(printf '%s' "${selector}" | sed 's/[\\()&|=!~]/\\&/g')"
    run_tool dotnet test -c Release --filter "FullyQualifiedName~${filter}" --logger trx --results-directory "${results}"
    code="${tool_code}"
    if test "${code}" = 0 && ! grep -qs '<UnitTestResult ' "${results}"/*.trx; then echo "no test matches the selector: ${selector}" >&2; code=1; fi
    test "${code}" = 0 || break
  done
  report_found trx dotnet-test "${report_dir}" -name '*.trx'
  exit "${code}"
}
