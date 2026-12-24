#!/usr/bin/env bash
# Sourced by the stage scripts whose tool has a report (Agent State NS-37.7). The report lines go to the file CI_REPORT_FILE
# names, else to the output. The variables are taken out of the environment here, so a test that runs such a script itself does
# not write into the report of its job. A script runs its tool with run_tool, has the report read with report, and ends with the
# exit code of the tool (tool_code), whatever the reading gave.
#
# report_dir          a folder of this run for the tool's reports: nothing of an earlier run is in it
# run_tool <command>  run it; tool_code is its exit code
# report <arguments of report_lines.py>
report_to="${CI_REPORT_FILE:-}"
unset CI_REPORT_FILE CI_REPORT_TOOL
report_program="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/report_lines.py"
report_dir="$(mktemp -d)"
trap 'rm -rf -- "${report_dir:?}"' EXIT
# Git Bash on Windows: the tools and Python are native programs
if command -v cygpath > /dev/null 2>&1; then report_dir="$(cygpath -m "${report_dir}")"; fi
tool_code=0
run_tool() { tool_code=0; "$@" || tool_code=$?; }
report() { CI_REPORT_FILE="${report_to}" python3 "${report_program}" "$@" || echo "report: no report lines (the step's log has what the tool said)"; }
