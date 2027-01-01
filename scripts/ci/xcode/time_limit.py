#!/usr/bin/env python3
"""One command under a time limit: an xcodebuild call (ci.yaml xcode.build_minutes, Agent State NS-50.17) or the
screenshots stage.

    time_limit.py --seconds N [--name WHAT] [--report FILE] [--keep-stderr] -- COMMAND...

The output is copied as it comes. The command gets a process group of its own, so that all it started can be stopped. A
command still running after N seconds is stopped: SIGTERM to the group, then SIGKILL once the group had GRACE seconds; the
last test that started and the last output line are printed and written as a report line, and the exit code is 124. A
cancel signal is passed on and the group is killed CANCEL_GRACE later, before the agent client kills the job (3 seconds).
The end of the command ends the call, whoever still holds its output.
"""
from __future__ import annotations

import argparse
import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import report_lines  # noqa: E402

# "Test Case '-[A b]' started.", "Test case 'A.b()' started", "Test b() started."; not a suite or the whole run
STARTED = re.compile(r"\bTest (?![Ss]uite\b|run\b).*\bstarted\b")
GRACE, CANCEL_GRACE = 10, 1.5  # seconds between the polite stop and the kill
DRAIN = 5  # the longest the output is still read after the command ended
POLL = 0.1


def stop(group: int, sign: int) -> None:
    try:
        os.killpg(group, sign)
    except (ProcessLookupError, PermissionError):  # macOS says the second of a group of ended processes
        pass


def alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class Output:
    """Copies the output and remembers the last line and the last test that started."""

    def __init__(self) -> None:
        self.test, self.last, self.rest = "none", "(no output)", b""

    def add(self, chunk: bytes) -> None:
        try:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
        except OSError:  # the reader of a cancelled job is gone; the group still has to be killed
            pass
        *lines, self.rest = (self.rest + chunk).split(b"\n")
        for line in lines:
            self._seen(line)

    def close(self) -> None:
        self._seen(self.rest)

    def _seen(self, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").strip()
        if text:
            self.last = text
            if STARTED.search(text):
                self.test = text


class Call:
    def __init__(self, command: list, seconds: int, keep_stderr: bool = False) -> None:
        self.cancelled, self.expired = 0, False
        self.kill_at = None  # when the group is killed, once it was asked to stop
        self.killed = False
        for sign in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sign, self._cancel)
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=None if keep_stderr else subprocess.STDOUT,
                                        start_new_session=True)
        self.limit = time.monotonic() + seconds

    def _cancel(self, sign: int, _frame) -> None:
        self.cancelled = self.cancelled or sign

    def _stop_when_due(self, ended: bool) -> None:
        now, group = time.monotonic(), self.process.pid
        if self.cancelled and (self.kill_at is None or self.kill_at > now + CANCEL_GRACE):
            stop(group, self.cancelled)
            self.kill_at = now + CANCEL_GRACE
        elif self.kill_at is None and not ended and now >= self.limit:
            self.expired = True
            stop(group, signal.SIGTERM)
            self.kill_at = now + GRACE
        if not self.killed and self.kill_at is not None and now >= self.kill_at:
            stop(group, signal.SIGKILL)
            self.killed = True

    def run(self) -> Output:
        output, pipe, open_, drain_until = Output(), self.process.stdout.fileno(), True, None
        while True:
            ended = self.process.poll() is not None
            self._stop_when_due(ended)
            ready = bool(select.select([pipe] if open_ else [], [], [], POLL)[0])
            if ready:
                chunk = os.read(pipe, 65536)
                open_ = bool(chunk)
                output.add(chunk)
            stopping = self.kill_at is not None and not self.killed and alive(self.process.pid)
            if ended and not stopping:
                drain_until = drain_until or time.monotonic() + DRAIN
                if not ready or time.monotonic() > drain_until:
                    output.close()
                    return output


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="time_limit.py")
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--name", default="xcodebuild")
    parser.add_argument("--report", default="")
    parser.add_argument("--keep-stderr", action="store_true")
    split = argv.index("--")
    args = parser.parse_args(argv[:split])
    call = Call(argv[split + 1:], args.seconds, args.keep_stderr)
    output = call.run()
    if call.cancelled:
        return 128 + call.cancelled
    code = call.process.returncode
    if not call.expired:
        return code if code >= 0 else 128 - code
    message = (f"{args.name} exceeded its limit of {args.seconds} seconds; last test started: {output.test}; "
               f"last output: {output.last}")
    print(f"error: {message}", file=sys.stderr, flush=True)
    if args.report:
        os.environ["CI_REPORT_FILE"] = args.report
    report_lines.write([report_lines.line_of(report_lines.finding("error", message, rule="time-limit"))])
    return 124


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
