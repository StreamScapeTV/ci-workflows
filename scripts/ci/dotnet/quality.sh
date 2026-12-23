#!/usr/bin/env bash
# .NET quality (docs/convention-ci.md, "Quality stage"): the common analyzers only, with PMD CPD over C# and TypeScript
# (a .NET project often carries a web client). No Roslyn or `dotnet format` SARIF: it needs a restore and a build of
# solutions that may sit in any folder, which is not robust for a stage that never fails on findings.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common cs typescript
quality_finish
