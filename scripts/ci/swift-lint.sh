#!/usr/bin/env bash
# Lint of the kinds xcode and swiftpm: ci.yaml's lint: section (NS-50.17), and SwiftLint (Agent State NS-51.12): one pinned version (quality-tools.tsv), the same on
# Linux and macOS, installed when missing (quality-tools.sh). A swiftlint already on the machine is not used. When
# SwiftLint cannot be installed or started, lint fails; it is never skipped.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${here}/quality-tools.sh"; . "${here}/xcode-common.sh"; . "${here}/report-common.sh"
fail() { echo "lint: $*" >&2; exit 1; }
xcode_root="$(pwd)"
format="$(xcode_yaml get lint.swift_format)"
code=0

swiftlint_lint() {
quality_tool_install swiftlint >&2 || fail "SwiftLint cannot be installed"
swiftlint="${QUALITY_TOOL_BIN}/swiftlint"
if test "$(uname -s)" = Linux; then
  # The release's dynamic binary loads SourceKit from the Swift toolchain (<toolchain>/usr/lib); without it the rules
  # that need SourceKit cannot run.
  runtime="$(swiftc -print-target-info | sed -n 's/.*"runtimeResourcePath": *"\([^"]*\)".*/\1/p')" && test -n "${runtime}" \
    || fail "SwiftLint cannot be started: no Swift toolchain (swiftc)"
  LINUX_SOURCEKIT_LIB_PATH="$(dirname "${runtime}")"
  test -f "${LINUX_SOURCEKIT_LIB_PATH}/libsourcekitdInProc.so" \
    || fail "SwiftLint cannot be started: no libsourcekitdInProc.so in ${LINUX_SOURCEKIT_LIB_PATH}"
  export LINUX_SOURCEKIT_LIB_PATH
  # The libraries installed with SwiftLint (quality-tools.tsv, kind deb).
  for libs in "${QUALITY_TOOL_BIN%/bin}"/root/usr/lib/*-linux-gnu; do
    if test -d "${libs}"; then export LD_LIBRARY_PATH="${libs}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"; fi
  done
fi
unset SWIFTLINT_DISABLE_SOURCEKIT
version="$("${swiftlint}" version)" || fail "SwiftLint cannot be started"
echo "lint: SwiftLint ${version}"
run_tool "${swiftlint}" lint --strict --reporter sarif --output "${report_dir}/swiftlint.sarif"
report sarif "${report_dir}/swiftlint.sarif" --tool swiftlint
}

# `swift format` of the runner's Swift toolchain over the folders of ci.yaml lint.swift_format.
format_lint() {
  local folder
  for folder in ${format}; do
    git ls-files -- "${folder}" | grep '\.swift$' > /dev/null \
      || fail "ci.yaml: lint.swift_format names ${folder}, which holds no tracked .swift file"
  done
  echo "lint: swift format lint --strict ${format}"
  run_tool swift format lint --strict --recursive ${format} 2> "${report_dir}/swift-format.txt"
  cat "${report_dir}/swift-format.txt" >&2
  report swift-format "${report_dir}/swift-format.txt" --tool swift-format --strict
}

# SwiftLint, unless the project chose swift format and has no SwiftLint configuration.
if test -z "${format}" || test -f .swiftlint.yml; then
  swiftlint_lint
  code="${tool_code}"
fi
if test -n "${format}"; then
  format_lint
  test "${code}" != 0 || code="${tool_code}"
fi
# lint.also runs whatever the linters found: one round shows everything
xcode_hook lint.also || test "${code}" != 0 || code=1
exit "${code}"
