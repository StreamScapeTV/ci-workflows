#!/usr/bin/env bash
# Upload the app bundle in CI_OUT/dist to Google Play track CI_PLAY_TRACK (default internal) for package CI_PACKAGE_NAME.
# A version code already in a completed release of that track ends as passed, "already released" (NS-50.15); the code
# anywhere else (another track, a draft, only an uploaded bundle) is refused with the place. A higher version code that
# testers of the track have (a completed or staged release, no draft) ends as passed, "replaced by CODE", with nothing
# uploaded (CW#1356). `play.sh --check` only reads that before the build: 0 go on, 10 nothing to upload (already
# released or replaced), else refused.
# CI_PACKAGE_NAME, else options.package_name, else the applicationId of android/app/build.gradle(.kts); CI_PLAY_TRACK, else
# options.play_track, else internal. The release is a completed one; Google's own message is printed when it refuses.
# A review that is running at Google is never cancelled: the commit is refused instead (ASS#942).
# Env: GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 (the service account's JSON key, base64).
set -euo pipefail
mode="${1:-}"
opt() { printf '%s' "${CI_OPTIONS_JSON:-}" | jq -r --arg k "$1" '.[$k] // empty' 2>/dev/null || true; }
CI_PACKAGE_NAME="${CI_PACKAGE_NAME:-$(opt package_name)}"; CI_PLAY_TRACK="${CI_PLAY_TRACK:-$(opt play_track)}"
if test -z "${CI_PACKAGE_NAME}"; then
  CI_PACKAGE_NAME="$(cat android/app/build.gradle* 2>/dev/null | sed -nE 's/^[[:space:]]*applicationId[[:space:]]*=?[[:space:]]*"([^"]+)".*/\1/p' | head -n 1 || true)"
fi
test -n "${CI_PACKAGE_NAME}" ||
  { echo "the Play package name is unknown: set options.package_name (without it, applicationId of android/app/build.gradle is read)" >&2; exit 2; }
test -n "${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64:-}" || { echo "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 is required" >&2; exit 2; }
GOOGLE_PLAY_SERVICE_ACCOUNT_JSON="$(printf '%s' "${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A)"
# the decoded account and its key, each line hidden from here on (NS-37.12)
printf '%s' "${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
work="$(mktemp -d)"; trap 'rm -rf "${work}"' EXIT
(umask 077 && jq -r .private_key <<<"${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON}" > "${work}/key.pem")
python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register < "${work}/key.pem"
b64() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
now="$(date +%s)"
claims="$(jq -nc --arg iss "$(jq -r .client_email <<<"${GOOGLE_PLAY_SERVICE_ACCOUNT_JSON}")" --argjson now "${now}" \
  '{iss: $iss, scope: "https://www.googleapis.com/auth/androidpublisher", aud: "https://oauth2.googleapis.com/token", iat: $now, exp: ($now + 600)}')"
unsigned="$(printf '{"alg":"RS256","typ":"JWT"}' | b64).$(printf '%s' "${claims}" | b64)"
assertion="${unsigned}.$(printf '%s' "${unsigned}" | openssl dgst -sha256 -sign "${work}/key.pem" | b64)"
# request <curl arguments>: the answer's body; a refusal prints Google's own message and ends the script.
request() {
  local status message
  status="$(curl -sS -o "${work}/reply" -w '%{http_code}' "$@")" || { echo "Google could not be reached" >&2; exit 1; }
  if test "${status}" -ge 300; then
    message="$(jq -r '.error.message? // .error_description // empty' "${work}/reply" 2>/dev/null || true)"
    echo "Google Play answered ${status}: ${message:-no message}" >&2
    [[ "${message}" != *"draft app"* ]] ||
      echo "This app was never published: do its first rollout once in Play Console. No draft release is made here." >&2
    ! jq -e 'any(.error.details[]?; .reason == "CHANGES_ALREADY_IN_REVIEW")' "${work}/reply" >/dev/null 2>&1 ||
      echo "A review is running at Google and was not cancelled. Release this version again when the review has ended." >&2
    exit 1
  fi
  cat "${work}/reply"
}
printf '%s' "${assertion}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
reply="$(request -d grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer -d "assertion=${assertion}" https://oauth2.googleapis.com/token)"
token="$(jq -r .access_token <<<"${reply}")"
printf '%s' "${token}" | python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register
api="https://androidpublisher.googleapis.com/androidpublisher/v3/applications/${CI_PACKAGE_NAME}/edits"
call() { request -H "Authorization: Bearer ${token}" "$@"; }
reply="$(call -X POST -H 'Content-Type: application/json' -d '{}' "${api}")"
edit="$(jq -r .id <<<"${reply}")"
track="${CI_PLAY_TRACK:-internal}"
# where the version code is: "track status" for each release that has it
tracks="$(call "${api}/${edit}/tracks")"
places="$(jq -r --arg code "${CI_BUILD_NUMBER}" '.tracks[]? | .track as $track | .releases[]?
  | select(any(.versionCodes[]?; tostring == $code)) | "\($track) \(.status)"' <<<"${tracks}")"
if grep -qxF "${track} completed" <<<"${places}"; then
  echo "version code ${CI_BUILD_NUMBER} is in a completed release of ${track}: already released, not uploaded again"
  test "${mode}" != --check || exit 10
  exit 0
fi
# replaced_by <track>: the highest version code its testers have, if it is above this build's; a draft reached nobody.
replaced_by() {
  jq -r --arg track "$1" --argjson code "${CI_BUILD_NUMBER}" \
    '[.tracks[]? | select(.track == $track) | .releases[]?
    | select(.status == "completed" or .status == "inProgress") | .versionCodes[]? | tonumber] | max // empty | select(. > $code)' <<<"${tracks}"
}
newer="$(replaced_by "${track}")"
if test -n "${newer}"; then
  echo "replaced by ${newer}: ${track} has a newer version code than ${CI_BUILD_NUMBER}, nothing is uploaded"
  test "${mode}" != --check || exit 10
  exit 0
fi
if test -z "${places}"; then
  bundles="$(call "${api}/${edit}/bundles")"
  if jq -e --arg code "${CI_BUILD_NUMBER}" 'any(.bundles[]?; .versionCode | tostring == $code)' <<<"${bundles}" >/dev/null; then
    places="no track (an uploaded bundle only)"
  fi
fi
if test -n "${places}"; then
  echo "version code ${CI_BUILD_NUMBER} is already on Google Play, not in a completed release of ${track}: $(paste -sd ',' - <<<"${places}"); not uploaded again" >&2
  exit 1
fi
test "${mode}" != --check || exit 0
aab="$(ls "${CI_OUT}"/dist/*.aab)"
reply="$(call -X POST -H 'Content-Type: application/octet-stream' --data-binary "@${aab}" \
  "https://androidpublisher.googleapis.com/upload/androidpublisher/v3/applications/${CI_PACKAGE_NAME}/edits/${edit}/bundles?uploadType=media")"
code="$(jq -r '.versionCode // "none"' <<<"${reply}" 2>/dev/null || echo unreadable)"
if test "${code}" != "${CI_BUILD_NUMBER}"; then  # the edit is not committed, so Google keeps nothing of it
  echo "Google Play took version code ${code}, asked for was ${CI_BUILD_NUMBER}: nothing was put on ${track}" >&2
  exit 1
fi
call -X PUT -H 'Content-Type: application/json' "${api}/${edit}/tracks/${track}" \
  -d "$(jq -nc --arg name "${CI_VERSION}" --arg code "${code}" '{releases: [{name: $name, versionCodes: [$code], status: "completed"}]}')" >/dev/null
# Google's default here cancels a running review and sends every waiting change
call -X POST "${api}/${edit}:commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW" >/dev/null
echo "uploaded version code ${code} to ${track}"
