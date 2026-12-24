#!/usr/bin/env bash
# .NET format check.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
reported dotnet-format dotnet-format "${report_dir}/format-report.json" dotnet format --verify-no-changes --report "${report_dir}"
