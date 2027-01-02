#!/usr/bin/env bash
# Flutter release of CI_PRODUCT_TARGET (default android): built once into CI_OUT and published from that build
# (docs/convention-ci.md, "A release builds once"). android -> Google Play; ios and macos -> App Store Connect; windows (MSIX)
# and linux (amd64 .deb) -> the private package registry; web -> Cloudflare. A version the destination already has is
# refused: by the registry and Cloudflare before the build. Google Play: the exact build where the release puts it ends as
# passed, "already released", before the build; App Store Connect says so at the upload (NS-50.15); the same number anywhere
# else is refused.
# `release.sh build` is the build step of a release, `release.sh` its release step (../publish/release-part.sh).
# ios and macos are only configured by flutter, then archived and exported by archive-apple.sh.
# CI_VERSION 1.2.3_45 is version 1.2.3, build 45 (a build number given separately wins).
# The registry holds one file per version, so a build number (options.build_number) is part of the version there.
# ci.yaml's release: section adds hooks and pinned tools (../publish/release-steps.sh, which has each target's steps).
# With CI_RELEASE_CHECK (release-check.sh, NS-50.16) the same steps run up to the upload, with no store credential and no upload script.
# shellcheck disable=SC2034  # n, v and kind are read by the sourced release-steps.sh
set -euo pipefail
kind=flutter; part="${1:-}"
here="$(cd "$(dirname "$0")" && pwd)"; p="${here}/../publish"; t="${CI_PRODUCT_TARGET:-android}"; d="${CI_OUT:?}/dist"; n="$(basename "$(git remote get-url origin 2>/dev/null || pwd)" .git | tr 'A-Z_' 'a-z-')"
. "${here}/../java.sh"; . "${p}/release-part.sh"; . "${p}/release-steps.sh"; [[ -z "${CI_RELEASE_CHECK:-}" ]] || start_release_check
b="$(printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r '.build_number // empty' 2>/dev/null || true)"; [[ "${CI_VERSION}" != *_* ]] || { b="${b:-${CI_VERSION##*_}}"; CI_BUILD_NUMBER="${CI_BUILD_NUMBER:-${b}}"; CI_VERSION="${CI_VERSION%_*}"; }; v=(--release --build-name "${CI_VERSION}" --build-number "${CI_BUILD_NUMBER}"); export CI_ALTOOL_TYPE="${t}" CI_EXPORT_OPTIONS="${t}/ExportOptions.plist"; mkdir -p "${d}"
export CI_PRODUCT_TARGET="${t}" CI_VERSION CI_BUILD_NUMBER; load_release_settings
flutter pub get; source "${p}/dart-defines.sh"
case "${t}" in
  android|ios|macos|windows|linux|web) ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
group="${t/#ios/apple}"; group="${group/#macos/apple}"; release_parts "${part}" "build_${group}" "publish_${group}"
