#!/usr/bin/env bash
# archive-apple.sh <ios|macos> <export dir> [xcodebuild archive arguments]: archive the configured Runner into
# CI_OUT/Runner.xcarchive and export it with the project's <ios|macos>/ExportOptions.plist. No Xcode account is needed:
# automatic signing gets its profiles with the App Store Connect API key (the APP_STORE_CONNECT_* names of testflight.sh).
# With CI_SIGNING_KEYCHAIN, Xcode is only run when it can see that keychain's identities (docs/apple-signing-keychain.md).
set -euo pipefail
t="$1"; d="$2"; shift 2
for name in APP_STORE_CONNECT_KEY_ID APP_STORE_CONNECT_ISSUER_ID APP_STORE_CONNECT_API_KEY_P8_BASE64; do
  test -n "${!name:-}" || { echo "${name} is required" >&2; exit 2; }
done
test -z "${CI_SIGNING_KEYCHAIN:-}" || python3 "$(dirname "$0")/../apple_signing_keychain.py" for-xcode
keys="$(mktemp -d)"; trap 'rm -rf "${keys}"' EXIT; key="${keys}/AuthKey_${APP_STORE_CONNECT_KEY_ID}.p8"
(umask 077 && printf '%s' "${APP_STORE_CONNECT_API_KEY_P8_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A > "${key}")
auth=(-allowProvisioningUpdates -authenticationKeyPath "${key}" -authenticationKeyID "${APP_STORE_CONNECT_KEY_ID}" -authenticationKeyIssuerID "${APP_STORE_CONNECT_ISSUER_ID}")
xcodebuild archive -workspace "${t}/Runner.xcworkspace" -scheme Runner -configuration Release "$@" -archivePath "${CI_OUT}/Runner.xcarchive" "${auth[@]}"
xcodebuild -exportArchive -archivePath "${CI_OUT}/Runner.xcarchive" -exportOptionsPlist "${t}/ExportOptions.plist" -exportPath "${d}" "${auth[@]}"
