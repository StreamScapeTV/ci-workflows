#!/usr/bin/env python3
"""Log writing of the release build and publish (ci_release.py).

* The product process never receives ``CI_SECRET_*`` values; it only sees credential *files* under
  the ephemeral home. Those values are used here to redact its output (log_redact.py, NS-37.12).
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
import log_redact  # noqa: E402


class LogFile:
    def __init__(self, path: Path, redactor: log_redact.Redactor):
        self.redactor = redactor
        self.redactor.refresh()  # no readable values, no output
        self.handle = path.open("ab", buffering=0)
        path.chmod(0o600)

    def add(self, line: bytes):
        self.redactor.refresh()
        self.handle.write(self.redactor(line))

    def close(self):
        self.handle.close()


def redactor_from_environment() -> log_redact.Redactor:
    return log_redact.Redactor(log_redact.values_from(os.environ), os.environ.get(log_redact.REGISTER, ""))
