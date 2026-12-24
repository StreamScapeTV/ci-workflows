#!/usr/bin/env bash
# .NET format check.
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
run_tool dotnet format --verify-no-changes --report "${report_dir}"
report dotnet-format "${report_dir}/format-report.json" --tool dotnet-format
exit "${tool_code}"
