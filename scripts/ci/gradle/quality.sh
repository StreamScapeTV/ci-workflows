#!/usr/bin/env bash
# Gradle quality (docs/convention-ci.md, "Quality stage"): the common analyzers and detekt (SARIF), with the
# project's detekt.yml (or config/detekt/detekt.yml) on top of the default rules when it has one; detekt reads the tracked Kotlin files.
set -euo pipefail
. "$(dirname "$0")/../quality-common.sh"
quality_common kotlin java
config="$(quality_config detekt.yml config/detekt/detekt.yml)" || config=""
detekt="$(command -v detekt-cli || command -v detekt || echo detekt-cli)"
quality_run_tracked detekt sarif "0 2" '*.kt *.kts' "${detekt}" -- --input @files, --excludes '**/build/**,**/generated/**' \
  ${config:+--build-upon-default-config --config "${config}"} --report "sarif:${QUALITY_OUT}/detekt.sarif"
quality_finish
