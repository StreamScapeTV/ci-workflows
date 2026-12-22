#!/usr/bin/env bash
# .NET format check.
set -euo pipefail
dotnet format --verify-no-changes
