#!/usr/bin/env bash
# Flutter release of CI_PRODUCT_TARGET (default android): built once into CI_OUT/dist and published by this same job
# (docs/convention-ci.md, "Targets"). android -> Google Play; ios and macos -> App Store Connect; windows (MSIX) and linux
# (amd64 .deb) -> the private package registry; web -> Cloudflare. A version the destination already has is refused:
# by the registry and Cloudflare before the build. Google Play and App Store Connect: the exact build where the release puts
# it ends as passed, "already released" (NS-50.15); the same number anywhere else is refused.
# ios and macos are only configured by flutter, then archived and exported by archive-apple.sh.
# CI_VERSION 1.2.3_45 is version 1.2.3, build 45 (a build number given separately wins).
# The registry holds one file per version, so a build number (options.build_number) is part of the version there.
# ci.yaml's release: section adds hooks and pinned tools (release-steps.sh). With CI_RELEASE_CHECK (release-check.sh,
# NS-50.16) the same steps run up to the upload, with no store credential and no upload script.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; p="${here}/../publish"; t="${CI_PRODUCT_TARGET:-android}"; d="${CI_OUT:?}/dist"; n="$(basename "$(git remote get-url origin 2>/dev/null || pwd)" .git | tr 'A-Z_' 'a-z-')"
. "${here}/release-steps.sh"
[[ -z "${CI_RELEASE_CHECK:-}" ]] || start_release_check
b="$(printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r '.build_number // empty' 2>/dev/null || true)"; [[ "${CI_VERSION}" != *_* ]] || { b="${b:-${CI_VERSION##*_}}"; CI_BUILD_NUMBER="${CI_BUILD_NUMBER:-${b}}"; CI_VERSION="${CI_VERSION%_*}"; }; v=(--release --build-name "${CI_VERSION}" --build-number "${CI_BUILD_NUMBER}"); export CI_ALTOOL_TYPE="${t}" CI_EXPORT_OPTIONS="${t}/ExportOptions.plist"; mkdir -p "${d}"
export CI_PRODUCT_TARGET="${t}" CI_VERSION CI_BUILD_NUMBER
load_release_settings
flutter pub get; source "${p}/dart-defines.sh"
case "${t}" in
  android) release_android ;;
  ios|macos) release_apple ;;
  windows) pv="${CI_VERSION}${b:+.${b}}"; f="${d}/${n}_${pv}_x64.msix"; bash "${p}/registry.sh" generic "${f}" --check
    run_hook before_build; flutter build windows "${v[@]}"; dart run msix:create --build-windows false --version "${CI_VERSION}.${b:-0}" --output-path "${d}" --output-name "${n}_${pv}_x64"
    before_upload "${f}"; bash "${p}/registry.sh" generic "${f}" ;;
  linux) pv="${CI_VERSION}${b:+-${b}}"; f="${d}/${n}_${pv}_amd64.deb"; bash "${p}/registry.sh" debian "${f}" --check
    run_hook before_build; flutter build linux "${v[@]}"; CI_VERSION="${pv}" bash "${here}/package-deb.sh" "${n}" "${f}"
    before_upload "${f}"; bash "${p}/registry.sh" debian "${f}" ;;
  web) bash "${p}/cloudflare.sh" --check; run_hook before_build; flutter build web --release; before_upload "$(pwd)/build/web"; bash "${p}/cloudflare.sh" ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
