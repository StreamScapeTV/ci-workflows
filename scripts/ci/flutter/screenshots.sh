#!/usr/bin/env bash
# flutter screenshots (scripts/ci/screenshots.sh); the target of a request that names none is android.
# screenshots.sh reads and reports the job with AGENT_STATE_URL and AGENT_STATE_KEY and keeps both from the project's code.
# A project with tools/screenshots/app.dart is drawn by the shared script beside this file (NS-55.2).
shared="$(cd "$(dirname "$0")" && pwd)"
exec "${shared}/../screenshots.sh" android "${shared}/screenshots/draw.py"
