#!/usr/bin/env bash
# .NET format check.
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
reported dotnet-format dotnet-format "${report_dir}/format-report.json" dotnet format --verify-no-changes --report "${report_dir}"
