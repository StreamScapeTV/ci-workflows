#!/usr/bin/env bash
# .NET tests (dotnet test builds only what the tests need).
set -euo pipefail
dotnet test -c Release
