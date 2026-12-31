#!/usr/bin/env bash
# sentry-symbols.sh <folder>...: after an upload to a store, the debug symbols in the folders go to the Sentry project
# ci.yaml release.sentry_project (organization streamscapetv, EU); no source code. Without the setting it does nothing.
# It never fails a release, the build is in the store already: every problem is a warning. Env: CI_OUT, CI_VERSION,
# SENTRY_AUTH_TOKEN (upload of debug symbols only), read by sentry-cli from the environment, never on a command line.
set -uo pipefail
test -z "${CI_RELEASE_CHECK:-}" || exit 0
here="$(cd "$(dirname "$0")" && pwd)"
project="$(python3 "${here}/../ci_yaml.py" get release.sentry_project)" ||
  { echo "WARNING: ci.yaml cannot be read, no debug symbols are sent to Sentry"; exit 0; }
test -n "${project}" || exit 0
warn() {
  echo "WARNING: the debug symbols of ${project} ${CI_VERSION:-}${CI_BUILD_NUMBER:+ (build ${CI_BUILD_NUMBER})} are not in Sentry: $*"
  exit 0
}
test -n "${SENTRY_AUTH_TOKEN:-}" || warn "there is no SENTRY_AUTH_TOKEN"
printf '%s' "${SENTRY_AUTH_TOKEN}" | python3 "${here}/../log_redact.py" register || warn "the token cannot be masked"
for folder in "$@"; do test -d "${folder}" || warn "there is no folder ${folder}"; done
# the pinned sentry-cli of quality-tools.tsv, into the job's own folder
CI_QUALITY_TOOLS_DIR="${CI_OUT:?}/tools"
. "${here}/../quality-tools.sh"
quality_tool_install sentry-cli || warn "sentry-cli could not be installed"
# run in CI_OUT, so no .sentryclirc of the project is read
(cd "${CI_OUT}" && SENTRY_URL=https://de.sentry.io sentry-cli debug-files upload --org streamscapetv --project "${project}" --no-sources "$@") ||
  warn "the upload failed"
