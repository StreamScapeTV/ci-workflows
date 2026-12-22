#!/usr/bin/env bash
# Gradle build (Android: the debug variant).
set -euo pipefail
if test -d app; then ./gradlew assembleDebug; else ./gradlew assemble; fi
