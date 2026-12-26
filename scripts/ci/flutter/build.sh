#!/usr/bin/env bash
# Flutter build step. In a release it makes the release file (release.sh build, NS-51.8); else a debug build of CI_PRODUCT_TARGET: android (default), ios, macos, windows, linux or web. One job per target;
# Agent State runs it on a machine or runner of that target's OS (android, linux and web on Linux).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
release="$(python3 "${here}/../release_artifact.py" wanted)"
test -z "${release}" || exec bash "${here}/release.sh" build
flutter pub get
case "${CI_PRODUCT_TARGET:-android}" in
  android) flutter build apk --debug ;;
  ios) flutter build ios --simulator --debug ;;
  macos|windows|linux) flutter build "${CI_PRODUCT_TARGET}" --debug ;;
  web) flutter build web ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
