#!/usr/bin/env bash
# Swift quality (docs/convention-ci.md, "Quality stage"): the common analyzers, SwiftLint with the project's
# .swiftlint.yml over the tracked Swift files (its excluded paths still apply), and Periphery when the project has a .periphery.yml.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common swift objectivec
quality_run_tracked swiftlint sarif "0 2" '*.swift' swiftlint -- lint --reporter sarif --quiet --force-exclude @files
if test -f .periphery.yml; then
  quality_run periphery codeclimate "0" periphery -- scan --format codeclimate --quiet
fi
quality_finish
