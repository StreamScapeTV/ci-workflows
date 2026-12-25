#!/usr/bin/env bash
# Upload the app bundle in CI_OUT/dist to Google Play track CI_PLAY_TRACK (default internal) for package CI_PACKAGE_NAME,
# unless Play already has that version code. CI_PACKAGE_NAME, else options.package_name, else the applicationId of
# android/app/build.gradle(.kts); CI_PLAY_TRACK, else options.play_track, else internal.
# Env: GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 (the service account's JSON key, base64).
set -euo pipefail
aab="$(ls "${CI_OUT}"/dist/*.aab)"
opt() { printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r --arg k "$1" '.[$k] // empty' 2>/dev/null || true; }
CI_PACKAGE_NAME="${CI_PACKAGE_NAME:-$(opt package_name)}"; CI_PLAY_TRACK="${CI_PLAY_TRACK:-$(opt play_track)}"
if test -z "${CI_PACKAGE_NAME}"; then
  CI_PACKAGE_NAME="$(cat android/app/build.gradle* 2>/dev/null | sed -nE 's/^[[:space:]]*applicationId[[:space:]]*=?[[:space:]]*"([^"]+)".*/\1/p' | head -n 1)"
fi
test -n "${CI_PACKAGE_NAME}" || { echo "the Play package name is unknown (options.package_name)" >&2; exit 2; }
test -n "${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64:-}" || { echo "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 is required" >&2; exit 2; }
GOOGLE_PLAY_SERVICE_ACCOUNT_JSON="$(printf '%s' "${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A)"
work="$(mktemp -d)"; trap 'rm -rf "${work}"' EXIT
(umask 077 && jq -r .private_key <<<"${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON}" > "${work}/key.pem")
b64() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now="$(date +%s)"
claims="$(jq -nc --arg iss "$(jq -r .client_email <<<"${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON}")" --argjson now "${now}" \
  '{iss: $iss, scope: "https://www.googleapis.com/auth/androidpublisher", aud: "https://oauth2.googleapis.com/token", iat: $now, exp: ($now + 600)}')"
unsigned="$(printf '{"alg":"RS256","typ":"JWT"}' | b64).$(printf '%s' "${claims}" | b64)"
assertion="${unsigned}.$(printf '%s' "${unsigned}" | openssl dgst -sha256 -sign "${work}/key.pem" | b64)"
printf '%s' "${assertion}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
token="$(curl -fsS -d grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer -d "assertion=${assertion}" https://oauth2.googleapis.com/token | jq -r .access_token)"
printf '%s' "${token}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
api="https://androidpublisher.googleapis.com/androidpublisher/v3/applications/${CI_PACKAGE_NAME}/edits"
call() { curl -fsS -H "Authorization: Bearer ${token}" "$@"; }
edit="$(call -X POST -H 'Content-Type: application/json' -d '{}' "${api}" | jq -r .id)"
if call "${api}/${edit}/bundles" | jq -e --argjson code "${CI_BUILD_NUMBER}" 'any(.bundles[]?; .versionCode == $code)' >/dev/null; then
  echo "version code ${CI_BUILD_NUMBER} is already on Google Play: not uploaded again" >&2; exit 1
fi
code="$(call -X POST -H 'Content-Type: application/octet-stream' --data-binary "@${aab}" \
  "https://androidpublisher.googleapis.com/upload/androidpublisher/v3/applications/${CI_PACKAGE_NAME}/edits/${edit}/bundles?uploadType=media" | jq -r .versionCode)"
call -X PUT -H 'Content-Type: application/json' "${api}/${edit}/tracks/${CI_PLAY_TRACK:-internal}" \
  -d "$(jq -nc --arg name "${CI_VERSION}" --arg code "${code}" '{releases: [{name: $name, versionCodes: [$code], status: "completed"}]}')" >/dev/null
call -X POST "${api}/${edit}:commit" >/dev/null
echo "uploaded version code ${code} to ${CI_PLAY_TRACK:-internal}"
