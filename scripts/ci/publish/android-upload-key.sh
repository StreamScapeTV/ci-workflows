#!/usr/bin/env bash
# Sourced by flutter/release.sh in the subshell of the Android build, so the variables and the EXIT trap end with it.
# A machine's job holds the vault's values as environment variables. Its upload key is, for each of the four names:
#   - a name ci.yaml maps (CI_YAML_MAPPED, set by ci_yaml.py): the variable ANDROID_PLAY_UPLOAD_*, which holds the named
#     secret; the mapping wins over the list;
#   - else, for a repository in FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES (the list GitHub reads as a variable) with any
#     FINANCE_ name held: the FINANCE_ANDROID_PLAY_UPLOAD_* variable.
# The key is written to a new temporary folder that is removed when the build ends (docs/convention-ci.md, "Targets").
# With neither, or CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH already set (GitHub), nothing is done and the machine's own key signs.
origin="$(git remote get-url origin 2>/dev/null | sed -E 's#/$##; s#\.git$##; s#^.*[:/]([^/:]+/[^/]+)$#\1#' | tr 'A-Z' 'a-z' || true)"
listed="$(printf ',%s,' "${FINANCE_ANDROID_PLAY_UPLOAD_REPOSITORIES:-}" | tr 'A-Z' 'a-z')"
held="${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEY_ALIAS:-}${FINANCE_ANDROID_PLAY_UPLOAD_KEY_PASSWORD:-}"
finance=""
if [[ -n "${held}" && -n "${origin}" && "${listed}" == *",${origin},"* ]]; then finance=yes; fi
mapped=" ${CI_YAML_MAPPED:-} "
if [[ -z "${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH:-}" && ( -n "${finance}" || "${mapped}" == *" ANDROID_PLAY_UPLOAD_"* ) ]]; then
  for name in KEYSTORE_BASE64 KEYSTORE_PASSWORD KEY_ALIAS KEY_PASSWORD; do
    from="ANDROID_PLAY_UPLOAD_${name}"
    if [[ -n "${finance}" && "${mapped}" != *" ${from} "* ]]; then from="FINANCE_${from}"; fi
    test -n "${!from:-}" || { echo "Android upload signing secret is unavailable: ${from}" >&2; exit 2; }
    printf -v "upload_${name}" '%s' "${!from}"
  done
  key_dir="$(mktemp -d)"
  trap 'rm -rf -- "${key_dir}"' EXIT
  trap 'exit 143' HUP INT TERM
  (umask 077 && printf '%s' "${upload_KEYSTORE_BASE64}" | tr -d ' \r\n' | openssl base64 -d -A > "${key_dir}/upload-key.jks")
  test -s "${key_dir}/upload-key.jks" || { echo "the Android upload keystore secret is not a base64 keystore" >&2; exit 2; }
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH="${key_dir}/upload-key.jks"
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD="${upload_KEYSTORE_PASSWORD}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_ALIAS="${upload_KEY_ALIAS}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_PASSWORD="${upload_KEY_PASSWORD}"
  unset upload_KEYSTORE_BASE64 upload_KEYSTORE_PASSWORD upload_KEY_ALIAS upload_KEY_PASSWORD from
fi
