#!/usr/bin/env bash
# Sourced by release-steps.sh in the subshell of the Android build, so the file and the EXIT trap end with it (NS-50.15).
# The Firebase client configuration goes to android/app/google-services.json (mode 600) and is removed however the build
# ends: the file CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH names, else the secret ANDROID_GOOGLE_SERVICES_JSON_BASE64 (a GitHub
# runner's release step holds it; on a machine only when ci.yaml maps it). A checkout that already has the file is refused. With neither, nothing happens.
services_from="${CI_ANDROID_PLAY_GOOGLE_SERVICES_PATH:-}"
services_base64=""
if [[ -z "${services_from}" && "${GITHUB_ACTIONS:-}" == true ]]; then
  services_base64="${ANDROID_GOOGLE_SERVICES_JSON_BASE64:-}"
elif [[ -z "${services_from}" && " ${CI_YAML_MAPPED:-} " == *" ANDROID_GOOGLE_SERVICES_JSON_BASE64 "* ]]; then
  services_base64="${ANDROID_GOOGLE_SERVICES_JSON_BASE64:-}"
  test -n "${services_base64}" || { echo "ci.yaml: the secret mapped to ANDROID_GOOGLE_SERVICES_JSON_BASE64 is missing or empty" >&2; exit 2; }
fi
if [[ -n "${services_from}${services_base64}" ]]; then
  services_to="android/app/google-services.json"
  [[ ! -e "${services_to}" && ! -L "${services_to}" ]] || { echo "the checkout already has ${services_to}: refused" >&2; exit 2; }
  trap 'rm -f -- "${services_to:?}"' EXIT
  trap 'exit 143' HUP INT TERM
  if [[ -n "${services_from}" ]]; then
    (umask 077 && cp -- "${services_from}" "${services_to}")
  else
    (umask 077 && printf '%s' "${services_base64}" | tr -d ' \r\n' | openssl base64 -d -A > "${services_to}")
  fi
  test -s "${services_to}" || { echo "the google-services.json secret holds no file" >&2; exit 2; }
  python3 "$(dirname "${BASH_SOURCE[0]}")/../log_redact.py" register < "${services_to}"  # the decoded file (NS-37.12)
  unset services_base64
fi
