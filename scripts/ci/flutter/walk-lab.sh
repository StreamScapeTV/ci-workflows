#!/usr/bin/env bash
# Flutter's part of the walk lab (../walk-lab.sh): where the debug app of a target lies after build.sh.
set -euo pipefail
kind="$(cd "$(dirname "$0")" && pwd)"
walk_lab_app() {
  case "$1" in
    ios) compgen -G 'build/ios/iphonesimulator/*.app' || true ;;
    android) compgen -G 'build/app/outputs/apk/debug/*.apk' || true ;;
    *) return 2 ;;
  esac
}
. "${kind}/../walk-lab.sh"
