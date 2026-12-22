#!/usr/bin/env bash
# Upload the ipa in CI_OUT/dist to TestFlight, unless App Store Connect already has that version and build number.
# Env: APP_STORE_CONNECT_API_KEY_ID, APP_STORE_CONNECT_API_ISSUER_ID, APP_STORE_CONNECT_API_KEY (.p8 text).
set -euo pipefail
ipa="$(ls "${CI_OUT}"/dist/*.ipa)"
keys="$(mktemp -d)"; trap 'rm -rf "${keys}"' EXIT
key="${keys}/AuthKey_${APP_STORE_CONNECT_API_KEY_ID}.p8"
printf '%s\n' "${APP_STORE_CONNECT_API_KEY}" > "${key}"
b64() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now="$(date +%s)"
claims="$(printf '{"iss":"%s","iat":%s,"exp":%s,"aud":"appstoreconnect-v1"}' "${APP_STORE_CONNECT_API_ISSUER_ID}" "${now}" "$((now + 600))")"
unsigned="$(printf '{"alg":"ES256","kid":"%s","typ":"JWT"}' "${APP_STORE_CONNECT_API_KEY_ID}" | b64).$(printf '%s' "${claims}" | b64)"
signature="$(printf '%s' "${unsigned}" | openssl dgst -sha256 -sign "${key}" | openssl asn1parse -inform DER \
  | awk -F: '/INTEGER/ { v = $NF; while (length(v) < 64) v = "0" v; printf "%s", substr(v, length(v) - 63) }' | xxd -r -p | b64)"
asc() { curl -fsSg -H "Authorization: Bearer ${unsigned}.${signature}" "https://api.appstoreconnect.apple.com/v1/$1"; }
unzip -p "${ipa}" 'Payload/*.app/Info.plist' > "${keys}/Info.plist"
bundle="$(plutil -extract CFBundleIdentifier raw "${keys}/Info.plist")"
short="$(plutil -extract CFBundleShortVersionString raw "${keys}/Info.plist")"
build="$(plutil -extract CFBundleVersion raw "${keys}/Info.plist")"
app="$(asc "apps?filter[bundleId]=${bundle}" | jq -r '.data[0].id')"
if test "$(asc "builds?filter[app]=${app}&filter[version]=${build}&filter[preReleaseVersion.version]=${short}&limit=1" | jq '.data | length')" != 0; then
  echo "${bundle} ${short} (${build}) is already on App Store Connect: not uploaded again" >&2; exit 1
fi
API_PRIVATE_KEYS_DIR="${keys}" xcrun altool --upload-app --type "${CI_ALTOOL_TYPE:-ios}" --file "${ipa}" \
  --apiKey "${APP_STORE_CONNECT_API_KEY_ID}" --apiIssuer "${APP_STORE_CONNECT_API_ISSUER_ID}"
