#!/usr/bin/env bash
# Xcode's part of the walk lab (../walk-lab.sh): where the debug app of the simulator lies after build.sh.
set -euo pipefail
kind="$(cd "$(dirname "$0")" && pwd)"
walk_lab_app() {
  test "$1" = ios || return 2
  compgen -G "${CI_OUT}/dd/Build/Products/*-iphonesimulator/*.app" | grep -v -- '-Runner\.app$' || true
}
. "${kind}/../walk-lab.sh"
