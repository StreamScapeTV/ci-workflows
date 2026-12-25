#!/usr/bin/env python3
"""One xcodebuild call under ci.yaml xcode.build_minutes (Agent State NS-50.17).

    time_limit.py --seconds N [--report FILE] -- COMMAND...

The output is copied line by line. A command still running after N seconds is stopped with everything it started, the
last test that started and the last output line are printed and written as a report line, and the exit code is 124.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import report_lines  # noqa: E402

# "Test Case '-[A b]' started.", "Test case 'A.b()' started", "Test b() started."; not a suite or the whole run
STARTED = re.compile(r"\bTest (?!Suite\b|run\b).*\bstarted\b")
GRACE = 10  # seconds between the polite stop and the kill


def stop(process: subprocess.Popen, sign: int) -> None:
    try:
        os.killpg(process.pid, sign)
    except ProcessLookupError:
        pass


def run(command: list, seconds: int) -> tuple:
    """(exit code, last test that started, last output line, whether the limit ended it)."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    expired = threading.Event()
    kill = threading.Timer(seconds + GRACE, stop, (process, signal.SIGKILL))

    def expire() -> None:
        if process.poll() is None:
            expired.set()
        stop(process, signal.SIGTERM)

    def cancelled(sign: int, _frame) -> None:  # the job is stopped: its processes are in a group of their own
        stop(process, sign)

    for sign in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sign, cancelled)
    timers = (threading.Timer(seconds, expire), kill)
    for timer in timers:
        timer.daemon = True
        timer.start()
    test, last = "none", "(no output)"
    for raw in process.stdout:
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        text = raw.decode("utf-8", "replace").strip()
        if text:
            last = text
            if STARTED.search(text):
                test = text
    code = process.wait()
    for timer in timers:
        timer.cancel()
    return code, test, last, expired.is_set()


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="time_limit.py")
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--report", default="")
    split = argv.index("--")
    args = parser.parse_args(argv[:split])
    code, test, last, expired = run(argv[split + 1:], args.seconds)
    if not expired:
        return code if code >= 0 else 128 - code
    message = f"xcodebuild exceeded its limit of {args.seconds} seconds; last test started: {test}; last output: {last}"
    print(f"error: {message}", file=sys.stderr, flush=True)
    if args.report:
        os.environ["CI_REPORT_FILE"] = args.report
    report_lines.write([report_lines.line_of(report_lines.finding("error", message, rule="time-limit"))])
    return 124


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
