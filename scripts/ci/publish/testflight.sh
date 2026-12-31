#!/usr/bin/env bash
# Upload to App Store Connect (TestFlight).
# On a machine (not a GitHub runner): the archive CI_OUT/*.xcarchive is uploaded by apple-export.sh with the account Xcode
# is signed in to (Settings > Accounts). No App Store Connect key is read; App Store Connect refuses a build number it
# already has, and only its answer that names this same version and build ends as passed, "already released".
# On a GitHub runner (GITHUB_ACTIONS=true): the ipa (iOS) or pkg (macOS, CI_ALTOOL_TYPE=macos) in CI_OUT/dist is uploaded
# with the key, unless App Store Connect already has that version and build number (then it passes, "already released").
# A pkg's version is read from the archive. Env: APP_STORE_CONNECT_KEY_ID, APP_STORE_CONNECT_ISSUER_ID, APP_STORE_CONNECT_API_KEY_P8_BASE64 (.p8, base64).
# After the upload, or when the build is there already, testflight_notes.py fills "What to Test"; it never fails the release.
set -euo pipefail
if test "${1:-}" != upload; then
  bash "$0" upload
  python3 "$(dirname "$0")/testflight_notes.py" || echo "WARNING: What to Test is not set, fill it in App Store Connect"
  exit 0
fi
if test "${GITHUB_ACTIONS:-}" != true; then
  upload="$(mktemp -d)"; trap 'rm -rf "${upload}"' EXIT
  code=0
  bash "$(dirname "$0")/apple-export.sh" upload "${upload}/export" 2>&1 | tee "${upload}/log" || code=$?
  test "${code}" != 0 || exit 0
  # Only Apple's answer that names this very build as uploaded before is a repeat; every other refusal stays one.
  info="$(find "${CI_OUT}" -maxdepth 1 -name '*.xcarchive' | sort | head -n 1)/Info.plist"
  short="$(plutil -extract ApplicationProperties.CFBundleShortVersionString raw "${info}" | sed 's/\./\\./g')"
  build="$(plutil -extract ApplicationProperties.CFBundleVersion raw "${info}" | sed 's/\./\\./g')"
  named="build (number |version )?[^0-9]{0,6}${build}[^0-9]{0,6} for (version number|train) [^0-9]{0,6}${short}([^0-9.]|\.[^0-9]|\.?$)"
  if grep 'Redundant Binary Upload' "${upload}/log" | grep -Eq "${named}"; then
    echo "App Store Connect already has this version and build: already released, not uploaded again"
    exit 0
  fi
  exit "${code}"
fi
ipa="$(find "${CI_OUT}/dist" -maxdepth 1 \( -name '*.ipa' -o -name '*.pkg' \) | sort | head -n 1)"
test -n "${ipa}" || { echo "no ipa or pkg in ${CI_OUT}/dist" >&2; exit 2; }
for name in APP_STORE_CONNECT_KEY_ID APP_STORE_CONNECT_ISSUER_ID APP_STORE_CONNECT_API_KEY_P8_BASE64; do
  test -n "${!name:-}" || { echo "${name} is required" >&2; exit 2; }
done
keys="$(mktemp -d)"; trap 'rm -rf "${keys}"' EXIT
key="${keys}/AuthKey_${APP_STORE_CONNECT_KEY_ID}.p8"
(umask 077 && printf '%s' "${APP_STORE_CONNECT_API_KEY_P8_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A > "${key}")
python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register < "${key}"  # the decoded key (NS-37.12)
b64() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now="$(date +%s)"
claims="$(printf '{"iss":"%s","iat":%s,"exp":%s,"aud":"appstoreconnect-v1"}' "${APP_STORE_CONNECT_ISSUER_ID}" "${now}" "$((now + 600))")"
unsigned="$(printf '{"alg":"ES256","kid":"%s","typ":"JWT"}' "${APP_STORE_CONNECT_KEY_ID}" | b64).$(printf '%s' "${claims}" | b64)"
signature="$(printf '%s' "${unsigned}" | openssl dgst -sha256 -sign "${key}" | openssl asn1parse -inform DER \
  | awk -F: '/INTEGER/ { v = $NF; while (length(v) < 64) v = "0" v; printf "%s", substr(v, length(v) - 63) }' | xxd -r -p | b64)"
printf '%s' "${unsigned}.${signature}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
asc() { curl -fsSg -H "Authorization: Bearer ${unsigned}.${signature}" "https://api.appstoreconnect.apple.com/v1/$1"; }
case "${ipa}" in
  *.ipa) unzip -p "${ipa}" 'Payload/*.app/Info.plist' > "${keys}/Info.plist" ;;
  *) cp "$(ls "${CI_OUT}"/*.xcarchive/Products/Applications/*.app/Contents/Info.plist | head -n 1)" "${keys}/Info.plist" ;;
esac
bundle="$(plutil -extract CFBundleIdentifier raw "${keys}/Info.plist")"
short="$(plutil -extract CFBundleShortVersionString raw "${keys}/Info.plist")"
build="$(plutil -extract CFBundleVersion raw "${keys}/Info.plist")"
# rows <request> <jq filter>: the filter's text for an answer with a list; a failed request or any other answer ends the script (CW#1342).
rows() {
  local answer
  answer="$(asc "$1")" || { echo "App Store Connect could not be asked (${1%%\?*}): nothing was uploaded" >&2; return 1; }
  jq -er "if (.data | type) == \"array\" then $2 else empty end" <<<"${answer}" 2>/dev/null ||
    { echo "App Store Connect gave an answer that cannot be read (${1%%\?*}): nothing was uploaded" >&2; return 1; }
}
app="$(rows "apps?filter[bundleId]=${bundle}" '.data[0].id // "none"')"
test "${app}" != none || { echo "App Store Connect has no app ${bundle}: create it there first" >&2; exit 1; }
platform=IOS; test "${CI_ALTOOL_TYPE:-ios}" != macos || platform=MAC_OS
state="$(rows "builds?filter[app]=${app}&filter[version]=${build}&filter[preReleaseVersion.version]=${short}&filter[preReleaseVersion.platform]=${platform}&limit=1" \
  'if .data == [] then "none" else .data[0].attributes.processingState // "unknown" end')"
case "${state}" in
  none) ;;
  VALID | PROCESSING) echo "${bundle} ${short} (${build}) is already on App Store Connect (${state}): already released, not uploaded again"; exit 0 ;;
  *) echo "${bundle} ${short} (${build}) is on App Store Connect but not usable (${state}): release a new build number" >&2; exit 1 ;;
esac
API_PRIVATE_KEYS_DIR="${keys}" xcrun altool --upload-app --type "${CI_ALTOOL_TYPE:-ios}" --file "${ipa}" \
  --apiKey "${APP_STORE_CONNECT_KEY_ID}" --apiIssuer "${APP_STORE_CONNECT_ISSUER_ID}"
