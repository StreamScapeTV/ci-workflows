#!/usr/bin/env bash
# Sourced by flutter/release.sh in the subshell of the Android build, so the variables and the EXIT trap end with it.
# A machine's job holds the vault's values as environment variables, the FINANCE_ upload key and
# FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES (the repository list GitHub reads as a variable) among them. A repository in that
# list signs with that key, written to a new temporary folder that is removed when the build ends (docs/convention-ci.md,
# "Targets"). Any other repository, no FINANCE_ key, or CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH already set (GitHub): nothing
# is done and the machine's own key signs.
origin="$(git remote get-url origin 2>/dev/null | sed -E 's#/$##; s#\.git$##; s#^.*[:/]([^/:]+/[^/]+)$#\1#' | tr 'A-Z' 'a-z' || true)"
listed="$(printf ',%s,' "${FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES:-}" | tr 'A-Z' 'a-z')"
held="${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEY_ALIAS:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEY_PASSWORD:-}"
if [[ -z "${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH:-}" && -n "${held}" && -n "${origin}" && "${listed}" == *",${origin},"* ]]; then
  for name in KEYSTORE_BASE64 KEYSTORE_PASSWORD KEY_ALIAS KEY_PASSWORD; do
    name="FINANCE_ANDROID_PLAY_UPLOAD_${name}"
    test -n "${!name:-}" || { echo "Android upload signing secret is unavailable: ${name}" >&2; exit 2; }
  done
  key_dir="$(mktemp -d)"
  trap 'rm -rf -- "${key_dir}"' EXIT
  trap 'exit 143' HUP INT TERM
  (umask 077 && printf '%s' "${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A > "${key_dir}/upload-key.jks")
  test -s "${key_dir}/upload-key.jks" || { echo "FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64 is not a base64 keystore" >&2; exit 2; }
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH="${key_dir}/upload-key.jks"
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD="${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_ALIAS="${FINANCE_ANDROID_PLAY_UPLOAD_KEY_ALIAS}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_PASSWORD="${FINANCE_ANDROID_PLAY_UPLOAD_KEY_PASSWORD}"
fi
