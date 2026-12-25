#!/usr/bin/env python3
"""Redact the job's secret values from one private text log, in place (log_redact.py, Agent State NS-37.12).

The log is rewritten atomically; nothing is printed except a count.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import log_redact  # noqa: E402

MAX_LOG_BYTES = 16 * 1024 * 1024


def main() -> int:
    path = Path(sys.argv[1])
    if path.is_symlink() or not path.is_file():
        raise SystemExit("log must be one regular non-symlink file")
    if path.stat().st_size > MAX_LOG_BYTES:
        raise SystemExit("log exceeds the reviewed text-evidence bound")
    redactor = log_redact.Redactor(log_redact.values_from(os.environ), os.environ.get(log_redact.REGISTER, ""))
    try:
        redactor.refresh()
    except log_redact.RedactError as error:
        raise SystemExit(f"log redaction: {error}") from None
    count, lines = 0, []
    for line in path.read_bytes().splitlines(keepends=True):
        clean, found = log_redact.replace(log_redact.plain(line), redactor.needles)
        lines.append(clean)
        count += found
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".scrub-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(b"".join(lines))
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(f"scrubbed {count} credential occurrence(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
