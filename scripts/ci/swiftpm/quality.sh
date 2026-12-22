#!/usr/bin/env bash
# Swift quality (docs/convention-ci.md, "Quality stage"): the common analyzers, SwiftLint with the project's
# .swiftlint.yml, and Periphery when the project has a .periphery.yml.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common swift objectivec
quality_run swiftlint sarif "0 2" swiftlint -- lint --reporter sarif --quiet
if test -f .periphery.yml; then
  quality_run periphery codeclimate "0" periphery -- scan --format codeclimate --quiet
fi
quality_finish
