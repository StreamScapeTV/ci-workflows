#!/usr/bin/env bash
# Flutter debug build for CI_PRODUCT_TARGET (android, ios or macos).
set -euo pipefail
flutter pub get
case "${CI_PRODUCT_TARGET:-android}" in
  android) flutter build apk --debug ;;
  ios) flutter build ios --simulator --debug ;;
  macos) flutter build macos --debug ;;
  *) echo "product_target must be android, ios or macos" >&2; exit 2 ;;
esac
