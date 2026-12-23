#!/usr/bin/env bash
# Android signed release bundle into CI_OUT/dist.
set -euo pipefail
./gradlew bundleRelease -PversionName="${CI_VERSION}" -PversionCode="${CI_BUILD_NUMBER}"
mkdir -p "${CI_OUT}/dist"
cp app/build/outputs/bundle/release/*.aab "${CI_OUT}/dist/"
