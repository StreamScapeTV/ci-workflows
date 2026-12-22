#!/usr/bin/env bash
# Gradle lint (Android: lintDebug).
set -euo pipefail
if test -d app; then ./gradlew lintDebug; else ./gradlew check -x test; fi
