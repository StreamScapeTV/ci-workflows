#!/usr/bin/env bash
# Sourced by ../xcode/release.sh: the build part and the publish part of an Xcode release (NS-51.8).
# shellcheck disable=SC2154  # p and xcode_root are set by the sourcing script and xcode_setup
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
  cd "${xcode_root:?}" || exit; xcode_enter_release
  guard_unpublished
  bash "${p}/testflight.sh"
  bash "${p}/sentry-symbols.sh" "${a}/dSYMs"
}
