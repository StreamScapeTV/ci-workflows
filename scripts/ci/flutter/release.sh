#!/usr/bin/env bash
# Flutter signed store build into CI_OUT/dist: app bundle (android) or ipa (ios).
set -euo pipefail
flutter pub get
mkdir -p "${CI_OUT}/dist"
if test "${CI_PRODUCT_TARGET:-android}" = ios; then
  flutter build ipa --release --build-name "${CI_VERSION}" --build-number "${CI_BUILD_NUMBER}" --export-options-plist ios/ExportOptions.plist
  cp build/ios/ipa/*.ipa "${CI_OUT}/dist/"
else
  flutter build appbundle --release --build-name "${CI_VERSION}" --build-number "${CI_BUILD_NUMBER}"
  cp build/app/outputs/bundle/release/*.aab "${CI_OUT}/dist/"
fi
