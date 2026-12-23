#!/usr/bin/env bash
# Xcode signed archive and App Store export into CI_OUT/dist (ExportOptions.plist at the repository root).
set -euo pipefail
xcodebuild archive -scheme "${CI_SCHEME}" -configuration Release -destination "generic/platform=${CI_PLATFORM:-iOS}" -archivePath "${CI_OUT}/App.xcarchive" MARKETING_VERSION="${CI_VERSION}" CURRENT_PROJECT_VERSION="${CI_BUILD_NUMBER}" ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"}
xcodebuild -exportArchive -archivePath "${CI_OUT}/App.xcarchive" -exportOptionsPlist ExportOptions.plist -exportPath "${CI_OUT}/dist"
