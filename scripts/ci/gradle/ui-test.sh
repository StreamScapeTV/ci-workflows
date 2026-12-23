#!/usr/bin/env bash
# Android instrumented tests on the attached device or emulator.
set -euo pipefail
./gradlew connectedDebugAndroidTest
