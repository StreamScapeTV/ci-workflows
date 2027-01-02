#!/usr/bin/env bash
# Gradle build (Android: the debug variant). In a release the signed bundle instead (release.sh build, NS-51.8).
set -euo pipefail
release="$(python3 "$(dirname "$0")/../release_artifact.py" wanted)"
test -z "${release}" || exec bash "$(dirname "$0")/release.sh" build
. "$(dirname "$0")/../java.sh"
if test -d app; then ./gradlew assembleDebug; else ./gradlew assemble; fi
