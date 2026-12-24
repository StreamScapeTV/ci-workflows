#!/usr/bin/env bash
# .NET build.
set -euo pipefail
. "$(dirname "$0")/../report-common.sh"
dotnet_build_reported
