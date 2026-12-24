#!/usr/bin/env bash
# Xcode signed archive and App Store export into CI_OUT/dist (ExportOptions.plist at the repository root), then TestFlight
# (../publish/testflight.sh). The GitHub workflows set CI_PUBLISH_SEPARATELY: their publish job uploads that file. Without
# it (a machine) Xcode may update the provisioning with its signed-in account.
set -euo pipefail
u=""; test -n "${CI_PUBLISH_SEPARATELY:-}" || u=-allowProvisioningUpdates
xcodebuild archive -scheme "${CI_SCHEME}" -configuration Release -destination "generic/platform=${CI_PLATFORM:-iOS}" -archivePath "${CI_OUT}/App.xcarchive" MARKETING_VERSION="${CI_VERSION}" CURRENT_PROJECT_VERSION="${CI_BUILD_NUMBER}" ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"} ${u}
xcodebuild -exportArchive -archivePath "${CI_OUT}/App.xcarchive" -exportOptionsPlist ExportOptions.plist -exportPath "${CI_OUT}/dist" ${u}
test -n "${CI_PUBLISH_SEPARATELY:-}" && exit 0
CI_ALTOOL_TYPE="$(printf '%s' "${CI_PLATFORM:-iOS}" | tr 'A-Z' 'a-z' | sed 's/^tvos$/appletvos/')" bash "$(dirname "$0")/../publish/testflight.sh"
