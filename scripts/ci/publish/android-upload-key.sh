#!/usr/bin/env bash
# Sourced by release-steps.sh in the subshell of the Android build and of the upload hook, so the variables and the EXIT trap
# end with it. A GitHub runner's release step holds the four ANDROID_PLAY_UPLOAD_* secrets, all required; a machine's job holds the vault's values as environment variables. When ci.yaml maps a name of the upload key
# (CI_YAML_MAPPED, set by ci_yaml.py), each of the four ANDROID_PLAY_UPLOAD_* variables holds its named secret.
# The key is written to a new temporary folder that is removed when the build ends (docs/convention-ci.md, "Targets").
# With neither, or CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH already set, nothing is done and the machine's own key signs.
if [[ -z "${CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH:-}" && ( "${GITHUB_ACTIONS:-}" == true || " ${CI_YAML_MAPPED:-} " == *" ANDROID_PLAY_UPLOAD_"* ) ]]; then
  upload=() # keystore (base64), its password, the key alias, the key password
  for name in KEYSTORE_BASE64 KEYSTORE_PASSWORD KEY_ALIAS KEY_PASSWORD; do
    from="ANDROID_PLAY_UPLOAD_${name}"
    test -n "${!from:-}" || { echo "Android upload signing secret is unavailable: ${from}" >&2; exit 2; }
    upload+=("${!from}")
  done
  key_dir="$(mktemp -d)"
  trap 'rm -rf -- "${key_dir}"' EXIT
  trap 'exit 143' HUP INT TERM
  (umask 077 && printf '%s' "${upload[0]}" | tr -d ' \r\n' | openssl base64 -d -A > "${key_dir}/upload-key.jks")
  test -s "${key_dir}/upload-key.jks" || { echo "the Android upload keystore secret is not a base64 keystore" >&2; exit 2; }
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    keytool -list -keystore "${key_dir}/upload-key.jks" -storepass "${upload[1]}" -alias "${upload[2]}" > /dev/null
  fi
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PATH="${key_dir}/upload-key.jks"
  export CI_ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD="${upload[1]}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_ALIAS="${upload[2]}"
  export CI_ANDROID_PLAY_UPLOAD_KEY_PASSWORD="${upload[3]}"
  unset upload from
fi
