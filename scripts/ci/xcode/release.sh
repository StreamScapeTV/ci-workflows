#!/usr/bin/env bash
# Xcode release of the project in the folder ci.yaml xcode.folder names, else whose ExportOptions.plist is at the
# repository root or in the one folder that has it (App/ExportOptions.plist). Scheme CI_SCHEME, else the only shared one. CI_VERSION 1.2.3_45 is version 1.2.3, build 45.
# On a GitHub runner: archive and App Store export into CI_OUT/dist, which the workflow's publish step uploads.
# On a machine: archive with the signed-in Xcode account (team APPLE_TEAM_ID when given), then ../publish/testflight.sh.
set -euo pipefail
. "$(dirname "$0")/../xcode-common.sh"
p="$(cd "$(dirname "$0")/../publish" && pwd)"
xcode_setup; xcode_enter_release
s="$(xcode_scheme)"; a="${CI_OUT}/App.xcarchive"
b="${CI_BUILD_NUMBER:-}"; [[ "${CI_VERSION}" != *_* ]] || b="${b:-${CI_VERSION##*_}}"
u=""; test "${GITHUB_ACTIONS:-}" = true || u=-allowProvisioningUpdates
xcodebuild_run archive -scheme "${s}" -configuration Release -destination "generic/platform=${CI_PLATFORM:-iOS}" -archivePath "${a}" MARKETING_VERSION="${CI_VERSION%_*}" ${b:+"CURRENT_PROJECT_VERSION=${b}"} ${APPLE_TEAM_ID:+"DEVELOPMENT_TEAM=${APPLE_TEAM_ID}"} ${CI_COMPILATION_CACHE_DIR:+COMPILATION_CACHE_ENABLE_CACHING=YES "COMPILATION_CACHE_CAS_PATH=${CI_COMPILATION_CACHE_DIR}"} ${u}
test "${GITHUB_ACTIONS:-}" != true || { xcodebuild_run -exportArchive -archivePath "${a}" -exportOptionsPlist ExportOptions.plist -exportPath "${CI_OUT}/dist"; exit; }
bash "${p}/testflight.sh"
