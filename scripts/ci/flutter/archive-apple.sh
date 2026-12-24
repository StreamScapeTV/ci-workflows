#!/usr/bin/env bash
# archive-apple.sh <ios|macos> <export dir> [xcodebuild archive arguments]: archive the configured Runner into
# CI_OUT/Runner.xcarchive and export it with the project's <ios|macos>/ExportOptions.plist, both with manual signing
# (../apple_manual_signing.py): the Apple Distribution identity of CI_SIGNING_KEYCHAIN and an App Store profile for it,
# so Xcode can create no certificate. The APP_STORE_CONNECT_* names of testflight.sh are used for the profile only.
# That is the GitHub runner. On a machine Xcode signs with its signed-in account and the project's settings, and only the
# archive is made: publish/testflight.sh uploads it.
set -euo pipefail
if test "${GITHUB_ACTIONS:-}" != true; then
  p="$1"; shift 2
  exec xcodebuild archive -workspace "${p}/Runner.xcworkspace" -scheme Runner -configuration Release "$@" -archivePath "${CI_OUT}/Runner.xcarchive" -allowProvisioningUpdates ${APPLE_TEAM_ID:+"DEVELOPMENT_TEAM=${APPLE_TEAM_ID}"}
fi
test -n "${CI_SIGNING_KEYCHAIN:-}" || { echo "CI_SIGNING_KEYCHAIN is required: the keychain holding the Apple Distribution identity" >&2; exit 2; }
s="$(cd "$(dirname "$0")/.." && pwd)"
python3 "${s}/apple_signing_keychain.py" for-xcode
python3 "${s}/apple_manual_signing.py" "$@"
