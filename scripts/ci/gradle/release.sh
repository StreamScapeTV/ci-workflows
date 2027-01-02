#!/usr/bin/env bash
# Android signed release bundle into CI_OUT/dist, then the upload of that file to Google Play (../publish/play.sh).
# `release.sh build` is the build step of a release, `release.sh` its release step (../publish/release-part.sh, NS-51.8).
# shellcheck disable=SC2034  # kind is read by the sourced release-part.sh
set -euo pipefail
kind=gradle
p="$(cd "$(dirname "$0")/../publish" && pwd)"
. "${p}/../java.sh"; . "${p}/release-part.sh"

build_gradle() {
  ./gradlew bundleRelease -PversionName="${CI_VERSION}" -PversionCode="${CI_BUILD_NUMBER}"
  cp app/build/outputs/bundle/release/*.aab "${CI_OUT}/dist/"
  artifact record --path "$(find "${CI_OUT}/dist" -maxdepth 1 -name '*.aab' | sort | head -n 1)"
}

publish_gradle() { guard_unpublished; bash "${p}/play.sh"; }

release_parts "${1:-}" build_gradle publish_gradle
