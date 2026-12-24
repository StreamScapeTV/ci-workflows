#!/usr/bin/env bash
# flutter screenshots (scripts/ci/screenshots.sh); the target of a request that names none is android.
exec "$(dirname "$0")/../screenshots.sh" android
