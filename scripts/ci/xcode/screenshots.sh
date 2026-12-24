#!/usr/bin/env bash
# xcode screenshots (scripts/ci/screenshots.sh); the target of a request that names none is ios.
exec "$(dirname "$0")/../screenshots.sh" ios
