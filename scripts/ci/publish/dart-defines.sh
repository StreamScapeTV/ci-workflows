#!/usr/bin/env bash
# Sourced by flutter/release.sh: appends to the build arguments v one --dart-define=NAME=value for each name ci.yaml maps
# that is built into the app of target t (ci_yaml.py, BUILT_IN). Without such a mapping v is unchanged. Nothing is printed.
# p is this folder. A mapped key that is missing or empty stops the release here, before the build.
# shellcheck disable=SC2154  # p, t and v are set by release.sh, which sources this
names="$(python3 "${p}/../ci_yaml.py" defines --target "${t}")"
for name in ${names}; do v+=("--dart-define=${name}=${!name}"); done
