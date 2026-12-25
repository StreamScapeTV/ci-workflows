#!/usr/bin/env bash
# release-check (Agent State NS-50.16): the steps of the release of CI_PRODUCT_TARGET (android, ios or macos) up to the
# upload, at the commit that is checked out, with the version of pubspec.yaml. Nothing is uploaded or tagged.
# Env as release.sh, without CI_VERSION and CI_BUILD_NUMBER (ignored) and without any store credential (removed).
set -euo pipefail
if git ls-files -s -- .ci/release.sh | grep -q '^100755 '; then
  echo "release-check cannot try a project's own .ci/release.sh: only the shared release can stop before the upload" >&2
  exit 2
fi
export CI_RELEASE_CHECK=1
exec bash "$(dirname "$0")/release.sh"
