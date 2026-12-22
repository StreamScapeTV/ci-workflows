#!/usr/bin/env bash
# Flutter integration tests on the device CI_DEVICE (else the default device).
set -euo pipefail
flutter pub get
flutter test integration_test ${CI_DEVICE:+-d "${CI_DEVICE}"}
