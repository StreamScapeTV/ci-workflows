#!/usr/bin/env bash
# flutter screenshots (scripts/ci/screenshots.sh); the target of a request that names none is android.
# screenshots.sh reads and reports the job with AGENT_STATE_URL and AGENT_STATE_KEY and keeps both from the project's code.
exec "$(dirname "$0")/../screenshots.sh" android
