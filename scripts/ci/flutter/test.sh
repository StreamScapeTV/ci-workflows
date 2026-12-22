#!/usr/bin/env bash
# Flutter unit and widget tests on the Dart VM (no app build).
set -euo pipefail
flutter pub get
flutter test
