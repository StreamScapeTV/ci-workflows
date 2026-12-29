#!/usr/bin/env bash
# Gradle's part of the walk lab (../walk-lab.sh): where the debug APK lies after build.sh.
set -euo pipefail
kind="$(cd "$(dirname "$0")" && pwd)"
walk_lab_app() {
  test "$1" = android || return 2
  find . \( -name .worktrees -o -name .scratch -o -name node_modules \) -prune -o \
    -type f -path '*/build/outputs/apk/*ebug/*.apk' ! -path '*/androidTest/*' -print
}
. "${kind}/../walk-lab.sh"
