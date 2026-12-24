#!/usr/bin/env bash
# Flutter integration tests (integration_test/) of CI_PRODUCT_TARGET: android on CI_DEVICE (else the default device), ios on
# the simulator CI_DEVICE (else iPhone 16), the desktop itself for macos, windows and linux (under xvfb without a display),
# and web through chromedriver with the project's test_driver/integration_test.dart.
set -euo pipefail
flutter pub get
# `flutter drive` (web) has no report
t="${CI_PRODUCT_TARGET:-android}"; . "$(dirname "$0")/../report-common.sh"
case "${t}" in
  android) flutter_reported flutter test integration_test ${CI_DEVICE:+-d "${CI_DEVICE}"} ;;
  ios) xcrun simctl boot "${CI_DEVICE:-iPhone 16}" 2>/dev/null || true; flutter_reported flutter test integration_test -d "${CI_DEVICE:-iPhone 16}" ;;
  macos|windows) flutter_reported flutter test integration_test -d "${t}" ;;
  linux) if test -n "${DISPLAY:-}"; then flutter_reported flutter test integration_test -d linux; else flutter_reported xvfb-run -a flutter test integration_test -d linux; fi ;;
  web) chromedriver --port=4444 >/dev/null 2>&1 & trap 'kill $! 2>/dev/null || true' EXIT; for f in integration_test/*_test.dart; do flutter drive --driver=test_driver/integration_test.dart --target="${f}" -d web-server; done ;;
  *) echo "product_target must be android, ios, macos, windows, linux or web" >&2; exit 2 ;;
esac
