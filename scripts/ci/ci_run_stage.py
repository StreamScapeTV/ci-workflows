#!/usr/bin/env python3
"""Log writing of the release build and publish (ci_release.py).

* The product process never receives ``CI_SECRET_*`` values; it only sees credential *files* under
  the ephemeral home. Those values are used here to redact its output.
* Output is scrubbed line by line and appended to the stage log file (flushed per line). It is never echoed
  to the GitHub step log. The shared ``actions/loki-log-stream`` action (started before the release, stopped
  with ``if: always()`` after it) pushes that growing file line by line to
  Loki (labels project, request_id, stage, source=github).
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_scrub_log  # noqa: E402


class LogFile:
    def __init__(self, path: Path, secrets: list):
        self.secrets = secrets
        self.handle = path.open("ab", buffering=0)
        path.chmod(0o600)

    def add(self, line: bytes):
        data, _ = ci_scrub_log.scrub(line, self.secrets)
        self.handle.write(data)

    def close(self):
        self.handle.close()


def secrets_from_environment() -> list:
    secrets = set()
    for name, value in os.environ.items():
        if name.startswith("CI_SECRET_") and value:
            secrets |= ci_scrub_log.variants(value)
    return sorted(secrets, key=len, reverse=True)
