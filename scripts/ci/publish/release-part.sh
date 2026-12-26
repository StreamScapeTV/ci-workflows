#!/usr/bin/env bash
# Sourced by the release.sh of flutter, xcode and gradle: a release builds once and publishes that file (Agent State
# NS-51.8). `release.sh build` is the pipeline's build step; `release.sh` is its release step, which publishes what the
# build step recorded, and builds it first where there is none. CI_OUT/dist holds the files of one build.
ci_scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# artifact <action> [arguments]: the record of the built file (release_artifact.py); a release check has its own.
# shellcheck disable=SC2154  # kind is set by the sourcing script
artifact() { python3 "${ci_scripts}/release_artifact.py" "$@" --kind "${kind}" ${CI_RELEASE_CHECK:+--check}; }

# Right before an upload: the file is still the recorded one.
still_the_file() { artifact verify > /dev/null || { echo "nothing is uploaded" >&2; exit 1; }; }

# The pipeline's second look for an already published version, with a token made for it (GitHub only).
guard_unpublished() {
  test -n "${UPLOAD_GUARD_TOKEN:-}" || return 0
  GH_TOKEN="${UPLOAD_GUARD_TOKEN}" REPOSITORY="${UPLOAD_GUARD_REPOSITORY}" ALLOW_TAG="${UPLOAD_GUARD_ALLOW_TAG}" \
    VERSION="${CI_VERSION}" bash "${ci_scripts}/publish/check-unpublished.sh"
}

# release_parts <"build" or ""> <build function> <publish function>: the publish function finds the file in ${file}.
release_parts() {
  local part="$1" code=0
  # a release check always builds anew
  test -z "${CI_RELEASE_CHECK:-}" || artifact forget
  file="$(artifact verify)" || code=$?
  case "${code}" in
    0) echo "the build of this commit is there: ${file} is used, nothing is built" ;;
    1|10)
      artifact forget
      if test "${code}" = 1 && test "${part}" != build; then echo "nothing is uploaded" >&2; exit 1; fi
      rm -rf -- "${CI_OUT:?}/dist"; mkdir -p "${CI_OUT}/dist"
      "$2" ;;
    *) exit "${code}" ;;
  esac
  test "${part}" != build || return 0
  file="$(artifact verify)" || { echo "nothing is uploaded" >&2; exit 1; }
  "$3"
}
