#!/usr/bin/env bash
# Flutter release of CI_PRODUCT_TARGET (default android): built once into CI_OUT/dist and published by this same job
# (docs/convention-ci.md, "Targets"). android -> Google Play; ios and macos -> App Store Connect; windows (MSIX) and linux
# (amd64 .deb) -> the private package registry; web -> Cloudflare. A version the destination already has is refused:
# by the registry and Cloudflare before the build, by Play and App Store Connect before the upload.
# ios and macos are only configured by flutter, then archived and exported by archive-apple.sh.
# CI_VERSION 1.2.3_45 is version 1.2.3, build 45 (a build number given separately wins).
# The registry holds one file per version, so a build number (options.build_number) is part of the version there.
set -euo pipefail
p="$(cd "$(dirname "$0")/../publish" && pwd)"; t="${CI_PRODUCT_TARGET:-android}"; d="${CI_OUT}/dist"; n="$(basename "$(git remote get-url origin 2>/dev/null || pwd)" .git | tr 'A-Z_' 'a-z-')"
b="$(printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r '.build_number // empty' 2>/dev/null || true)"; [[ "${CI_VERSION}" != *_* ]] || { b="${b:-${CI_VERSION##*_}}"; CI_BUILD_NUMBER="${CI_BUILD_NUMBER:-${b}}"; CI_VERSION="${CI_VERSION%_*}"; }; v=(--release --build-name "${CI_VERSION}" --build-number "${CI_BUILD_NUMBER}"); export CI_ALTOOL_TYPE="${t}" CI_EXPORT_OPTIONS="${t}/ExportOptions.plist"; mkdir -p "${d}"; flutter pub get; source "${p}/dart-defines.sh"
case "${t}" in
  android) (source "${p}/android-upload-key.sh"; flutter build appbundle "${v[@]}"); cp build/app/outputs/bundle/release/*.aab "${d}/"; bash "${p}/play.sh" ;;
  ios) flutter build ios --config-only "${v[@]}"; bash "$(dirname "$0")/archive-apple.sh" ios "${d}" -destination generic/platform=iOS; bash "${p}/testflight.sh" ;;
  macos) flutter build macos --config-only "${v[@]}"; bash "$(dirname "$0")/archive-apple.sh" macos "${d}"; bash "${p}/testflight.sh" ;;
  windows) pv="${CI_VERSION}${b:+.${b}}"; f="${d}/${n}_${pv}_x64.msix"; bash "${p}/registry.sh" generic "${f}" --check; flutter build windows "${v[@]}"; dart run msix:create --build-windows false --version "${CI_VERSION}.${b:-0}" --output-path "${d}" --output-name "${n}_${pv}_x64"; bash "${p}/registry.sh" generic "${f}" ;;
  linux) pv="${CI_VERSION}${b:+-${b}}"; f="${d}/${n}_${pv}_amd64.deb"; bash "${p}/registry.sh" debian "${f}" --check; flutter build linux "${v[@]}"; CI_VERSION="${pv}" bash "$(dirname "$0")/package-deb.sh" "${n}" "${f}"; bash "${p}/registry.sh" debian "${f}" ;;
  web) bash "${p}/cloudflare.sh" --check; flutter build web --release; bash "${p}/cloudflare.sh" ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
