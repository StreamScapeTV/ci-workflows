#!/usr/bin/env bash
# Xcode build of CI_SCHEME for the simulator of CI_PRODUCT_TARGET (ios, tvos) or macOS, unsigned. With ci.yaml xcode.build,
# one build per line of it; with xcode.packages, a Debug build also compiles the package tests the test stage runs.
# shellcheck disable=SC2154  # report_dir and tool_code come from report-common.sh
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
. "$(dirname "$0")/../report-common.sh"
xcode_setup
packages="$(xcode_yaml get xcode.packages)"
builds="$(xcode_yaml builds --configuration "${CI_BUILD_CONFIGURATION:-}" --target "${CI_PRODUCT_TARGET:-}")"
debug=""
if test -n "${builds}"; then
  case $'\n'"${builds}" in *$'\n'[Dd]ebug$'\t'*) debug=1 ;; esac
elif test "${CI_BUILD_CONFIGURATION:-}" != release; then
  debug=1
fi
# before anything is built: a package that cannot be tested fails the stage at its start
test -z "${packages}" || test -z "${debug}" || xcode_packages_prepare
xcode_hook build.before
xcode_enter
s="$(xcode_scheme)"

# build_one <name of the result bundle> <destination> [configuration]
build_one() {
  run_tool xcodebuild_run build -resultBundlePath "${report_dir}/$1.xcresult" -scheme "${s}" ${3:+-configuration "$3"} -destination "$2" -derivedDataPath "${CI_OUT}/dd" CODE_SIGNING_ALLOWED=NO ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
  report xcresult "${report_dir}/$1.xcresult" --tool xcodebuild
}

if test -z "${builds}"; then
  case "${CI_PRODUCT_TARGET:-ios}" in ios) dest="generic/platform=iOS Simulator" ;; tvos) dest="generic/platform=tvOS Simulator" ;; *) dest="platform=macOS" ;; esac
  build_one build "${dest}"
else
  number=0
  while IFS=$'\t' read -r -u 3 configuration dest; do
    number=$((number + 1))
    echo "build ${number}: ${configuration}, ${dest}"
    build_one "build-${number}" "${dest}" "${configuration}"
    test "${tool_code}" = 0 || break
  done 3<<< "${builds}"
fi
if test "${tool_code}" = 0 && test -n "${packages}" && test -n "${debug}"; then
  xcode_packages_run build-for-testing "${report_dir}/packages.xcresult"
  report xcresult "${report_dir}/packages.xcresult" --tool xcodebuild
fi
exit "${tool_code}"
