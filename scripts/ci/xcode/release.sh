#!/usr/bin/env bash
# Xcode release of the project in the folder ci.yaml xcode.folder names, else whose ExportOptions.plist is at the
# repository root or in the one folder that has it (App/ExportOptions.plist). Scheme CI_SCHEME, else the only shared one. CI_VERSION 1.2.3_45 is version 1.2.3, build 45.
# `release.sh build` is the build step of a release, `release.sh` its release step (../publish/release-part.sh, NS-51.8).
# On a GitHub runner: archive and App Store export into CI_OUT/dist, then the upload of that file.
# On a machine: archive with the signed-in Xcode account (team APPLE_TEAM_ID when given), then ../publish/testflight.sh.
# shellcheck disable=SC2034  # kind is read by the sourced release-part.sh
set -euo pipefail
kind=xcode
. "$(dirname "$0")/../xcode-common.sh"; . "$(dirname "$0")/../report-common.sh"
p="$(cd "$(dirname "$0")/../publish" && pwd)"
. "${p}/release-part.sh"
. "${p}/release-xcode.sh"
release_parts "${1:-}" build_xcode publish_xcode
