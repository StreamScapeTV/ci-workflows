#!/usr/bin/env bash
# apple-export.sh <export|upload> <export dir>: a machine's export of the archive in CI_OUT with the export options
# CI_EXPORT_OPTIONS (else ExportOptions.plist) and the account Xcode is signed in to. `export` only writes the ipa or pkg
# into the folder; `upload` sends the archive to App Store Connect.
set -euo pipefail
work="$(mktemp -d)"; trap 'rm -rf "${work:?}"' EXIT
cp "${CI_EXPORT_OPTIONS:-ExportOptions.plist}" "${work}/ExportOptions.plist"
plutil -replace destination -string "$1" "${work}/ExportOptions.plist"
plutil -replace method -string app-store-connect "${work}/ExportOptions.plist"
plutil -replace manageAppVersionAndBuildNumber -bool NO "${work}/ExportOptions.plist"
xcodebuild -exportArchive -archivePath "$(find "${CI_OUT}" -maxdepth 1 -name '*.xcarchive' | sort | head -n 1)" \
  -exportOptionsPlist "${work}/ExportOptions.plist" -exportPath "$2" -allowProvisioningUpdates
