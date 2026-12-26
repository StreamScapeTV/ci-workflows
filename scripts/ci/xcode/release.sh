#!/usr/bin/env bash
# Xcode release of the project in the folder ci.yaml xcode.folder names, else whose ExportOptions.plist is at the
# repository root or in the one folder that has it (App/ExportOptions.plist). Scheme CI_SCHEME, else the only shared one. CI_VERSION 1.2.3_45 is version 1.2.3, build 45.
# `release.sh build` is the build step of a release, `release.sh` its release step (../publish/release-part.sh, NS-51.8).
# On a GitHub runner: archive and App Store export into CI_OUT/dist, then the upload of that file.
# On a machine: archive with the signed-in Xcode account (team APPLE_TEAM_ID when given), then ../publish/testflight.sh.
set -euo pipefail
kind=xcode
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
p="$(cd "$(dirname "$0")/../publish" && pwd)"
. "${p}/release-part.sh"
xcode_setup
a="${CI_OUT:?}/App.xcarchive"
case "${CI_PRODUCT_TARGET:-}" in tvos) export CI_ALTOOL_TYPE=appletvos ;; macos) export CI_ALTOOL_TYPE=macos ;; *) export CI_ALTOOL_TYPE=ios ;; esac

build_xcode() {
  local s b u="" built="${a}"
  xcode_hook build.before
  xcode_enter_release
  s="$(xcode_scheme)"
  b="${CI_BUILD_NUMBER:-}"; [[ "${CI_VERSION}" != *_* ]] || b="${b:-${CI_VERSION##*_}}"
  test "${GITHUB_ACTIONS:-}" = true || u=-allowProvisioningUpdates
  rm -rf -- "${a:?}"
  xcodebuild_run archive -scheme "${s}" -configuration Release -destination "generic/platform=${CI_PLATFORM:-iOS}" -archivePath "${a}" MARKETING_VERSION="${CI_VERSION%_*}" ${b:+"CURRENT_PROJECT_VERSION=${b}"} ${APPLE_TEAM_ID:+"DEVELOPMENT_TEAM=${APPLE_TEAM_ID}"} ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"} ${u}
  if test "${GITHUB_ACTIONS:-}" = true; then
    xcodebuild_run -exportArchive -archivePath "${a}" -exportOptionsPlist ExportOptions.plist -exportPath "${CI_OUT}/dist"
    built="$(find "${CI_OUT}/dist" -maxdepth 1 \( -name '*.ipa' -o -name '*.pkg' \) | sort | head -n 1)"
    test -n "${built}" || { echo "the export made no ipa or pkg" >&2; exit 2; }
  fi
  artifact record --path "${built}"
}

publish_xcode() {
  # testflight.sh reads the project's ExportOptions.plist
  cd "${xcode_root}"; xcode_enter_release
  guard_unpublished
  bash "${p}/testflight.sh"
}

release_parts "${1:-}" build_xcode publish_xcode
