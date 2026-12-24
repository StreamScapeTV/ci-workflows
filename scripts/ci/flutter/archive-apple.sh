#!/usr/bin/env bash
# archive-apple.sh <ios|macos> <export dir> [xcodebuild archive arguments]: archive the configured Runner into
# CI_OUT/Runner.xcarchive and export it with the project's <ios|macos>/ExportOptions.plist, both with manual signing
# (../apple_manual_signing.py): the Apple Distribution identity of CI_SIGNING_KEYCHAIN and an App Store profile for it,
# so Xcode can create no certificate. The APP_STORE_CONNECT_* names of testflight.sh are used for the profile only.
# Without CI_SIGNING_KEYCHAIN (a machine whose Xcode is signed in) Xcode signs with its account and the project's settings.
set -euo pipefail
if test -z "${CI_SIGNING_KEYCHAIN:-}"; then
  p="$1"; d="$2"; shift 2; a="${CI_OUT}/Runner.xcarchive"
  xcodebuild archive -workspace "${p}/Runner.xcworkspace" -scheme Runner -configuration Release "$@" -archivePath "${a}" -allowProvisioningUpdates ${APPLE_TEAM_ID:+"DEVELOPMENT_TEAM=${APPLE_TEAM_ID}"}
  exec xcodebuild -exportArchive -archivePath "${a}" -exportOptionsPlist "${p}/ExportOptions.plist" -exportPath "${d}" -allowProvisioningUpdates
fi
s="$(cd "$(dirname "$0")/.." && pwd)"
python3 "${s}/apple_signing_keychain.py" for-xcode
python3 "${s}/apple_manual_signing.py" "$@"
