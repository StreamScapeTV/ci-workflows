#!/usr/bin/env bash
# Flutter lint.
set -euo pipefail
flutter pub get
dart format --output=none --set-exit-if-changed .
flutter analyze
