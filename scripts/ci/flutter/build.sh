#!/usr/bin/env bash
# Flutter build of CI_PRODUCT_TARGET: android (default), ios, macos, windows, linux or web; in a release the release file
# (release.sh build, NS-51.8), else a debug build. One job per target; Agent State runs it on a machine or runner of that target's OS (android, linux and web on Linux).
set -euo pipefail
release="$(python3 "$(dirname "$0")/../release_artifact.py" wanted)"
test -z "${release}" || exec bash "$(dirname "$0")/release.sh" build
. "$(dirname "$0")/../java.sh"; flutter pub get
case "${CI_PRODUCT_TARGET:-android}" in
  android) flutter build apk --debug ;;
  ios) flutter build ios --simulator --debug ;;
  macos|windows|linux) flutter build "${CI_PRODUCT_TARGET}" --debug ;;
  web) flutter build web ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
