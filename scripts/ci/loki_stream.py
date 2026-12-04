#!/usr/bin/env python3
"""Stream a growing stage log to Loki (standard library only).

Central CI jobs push their log lines straight to Loki over the private network while the stage
runs (owner decision, 2 Dec 2026: no log object is uploaded to S3; the lines are visible in Grafana
as the job proceeds). Every line carries the labels project, request_id, stage, source=github, service_name=ci and
os (RUNNER_OS), and Loki structured metadata (shown as fields by Grafana, never part of the line): level (error | warn |
info) and step (the last "== <step>", "## stage <name>" or "##[group]<name>" marker line). This is log format v1, the
same as the agent-runner's (codex-skills #680; its test vectors are the contract). The line text is unchanged.

Secrets are scrubbed (CI_SECRET_* values, also as \\n-escaped, JSON-escaped, URL-quoted and base64)
before any byte leaves the job. The last max-secret-length minus one scrubbed bytes are held back
and re-scrubbed with the next bytes, so a secret split across two rounds is never pushed; a
trailing partial line is held until its newline arrives or the stage ends.

A failed push fails the job: every error names Loki and the cause, and the process exits 1.
Loki on the private network takes no credential, so the uploader process holds none.
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Mapping

DEFAULT_URL = "https://loki.faruqi.dev"
PUSH_PATH = "/loki/api/v1/push"
READ_LIMIT_BYTES = 1024 * 1024
ANCHOR_BYTES = 4096
MIN_ANCHOR_BYTES = 64
MAX_LINE_BYTES = 60 * 1024
MAX_BATCH_BYTES = 900 * 1024
INTERVAL_SECONDS = 2
ATTEMPTS = 3
RETRY_DELAYS_SECONDS = (1, 2)
TIMEOUT_SECONDS = 15
MIN_VARIANT_BYTES = 6
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
SERVICE_NAME = "ci"
ERROR_RE = re.compile(r"\b(errors?|fatal|failed|failures?|exceptions?|traceback|panic)\b", re.IGNORECASE)
NOT_ERROR_RE = re.compile(r"\b(0|no|zero) (errors?|failures?|failed)\b", re.IGNORECASE)
WARN_RE = re.compile(r"\bwarn(ing)?s?\b", re.IGNORECASE)
# A line that starts with a pass or info mark, an ok/PASS result or a shell trace ("+ ") reports no problem even when it names one: info (codex-skills #681).
PASS_RE = re.compile(r"^[ \t]*(✔|✓|√|ok [0-9]|PASS |\+ )")  # ASCII-only classes: the same answers as the runner's lineLevel
STEP_RE = re.compile(r"^(?:== |## stage |##\[group\])(.+)$")


# A severity the source set itself (log format v1, owner 4 Dec 2026): the GitHub-style markers a build tool's formatter or a repository's `.ci` wrapper writes
# (`##[error]`, `##[warning]`, xcbeautify's `::error ...` and `::warning ...`). They win over every guess below.
ERROR_MARK_RE = re.compile(r"^(##\[error\]|::error[ :])")
WARN_MARK_RE = re.compile(r"^(##\[warning\]|::warning[ :])")


def line_level(line: str) -> str:
    """error | warn | info. A source marker decides first; else a line that says nothing failed is not an error; "0 errors, 3 failed" counts as info (known limit)."""
    if ERROR_MARK_RE.match(line):
        return "error"
    if WARN_MARK_RE.match(line):
        return "warn"
    if PASS_RE.match(line):
        return "info"
    if ERROR_RE.search(line) and not NOT_ERROR_RE.search(line):
        return "error"
    return "warn" if WARN_RE.search(line) else "info"


def line_step(line: str) -> str | None:
    """The step a marker line opens, or None for any other line."""
    match = STEP_RE.match(line)
    return (match.group(1).strip()[:80] or None) if match else None


class LokiError(RuntimeError):
    def __init__(self, cause: str) -> None:
        super().__init__(f"Loki log push failed: {cause}")


def scrub_values(environ: Mapping[str, str]) -> list[bytes]:
    values: list[bytes] = []
    for name, value in environ.items():
        if not value or not name.startswith("CI_SECRET_"):
            continue
        raw = value.encode()
        candidates = [raw, raw.replace(b"\n", b"\\n"), json.dumps(value)[1:-1].encode(),
                      urllib.parse.quote(value, safe="").encode(), base64.b64encode(raw), base64.urlsafe_b64encode(raw)]
        for line in value.splitlines():
            if len(line.strip().encode()) >= MIN_VARIANT_BYTES:
                candidates.append(line.strip().encode())
        for candidate in candidates:
            if candidate and (candidate == raw or len(candidate) >= MIN_VARIANT_BYTES) and candidate not in values:
                values.append(candidate)
    return sorted(values, key=len, reverse=True)


def scrub(data: bytes, values: list[bytes]) -> bytes:
    for value in values:
        data = data.replace(value, b"[REDACTED]")
    return data


def push_url(base: str) -> str:
    base = base.rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LokiError(f"loki_url {base!r} is not an http(s) URL")
    return base + PUSH_PATH


def transport_url(base: str) -> str:
    """Resolve HTTP tailnet peers when hosted macOS preserves its system DNS.

    private-git intentionally joins with --accept-dns=false on macOS. Ask the
    already joined Tailscale client for this exact peer rather than changing the
    runner's DNS or hardcoding a peer address. HTTPS retains normal TLS/DNS.
    """
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname or ""
    if parsed.scheme != "http" or not host.endswith(".ts.net"):
        return base
    try:
        socket.getaddrinfo(host, parsed.port or 80, type=socket.SOCK_STREAM)
        return base
    except socket.gaierror:
        pass
    try:
        result = subprocess.run(["tailscale", "ip", "-4", host], check=True,
                                capture_output=True, text=True, timeout=8)
        address = ipaddress.IPv4Address(result.stdout.strip())
        if address not in ipaddress.IPv4Network("100.64.0.0/10"):
            raise ValueError()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise LokiError("cannot resolve the configured tailnet log host") from None
    netloc = str(address) + (f":{parsed.port}" if parsed.port else "")
    return urllib.parse.urlunsplit(parsed._replace(netloc=netloc))


class LokiClient:
    def __init__(self, base_url: str, *, opener: Callable[..., object] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.url = push_url(transport_url(base_url))
        self._opener = opener or (lambda *a, **k: urllib.request.urlopen(*a, **k))
        self._sleep = sleep

    def push(self, labels: Mapping[str, str], entries: list[tuple], *,
             attempts: int = ATTEMPTS, timeout: float = TIMEOUT_SECONDS) -> None:
        body = json.dumps({"streams": [{"stream": dict(labels),
                                        "values": [[str(entry[0]), entry[1], *entry[2:]] for entry in entries]}]}).encode()
        last = ""
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(self.url, data=body, method="POST",
                                             headers={"content-type": "application/json"})
            try:
                with self._opener(request, timeout=timeout):  # type: ignore[operator]
                    return
            except urllib.error.HTTPError as exc:
                last = f"HTTP {exc.code} from {self.url}"
                if not (exc.code in (408, 429) or 500 <= exc.code <= 599):
                    raise LokiError(last) from None
            except (OSError, urllib.error.URLError) as exc:
                last = f"cannot reach {self.url} ({getattr(exc, 'reason', exc)})"
            if attempt < attempts:
                self._sleep(RETRY_DELAYS_SECONDS[min(attempt - 1, len(RETRY_DELAYS_SECONDS) - 1)])
        raise LokiError(last)


class LogStreamer:
    """Push the scrubbed growing log, line by line, in batches of one Loki stream."""

    def __init__(self, client: LokiClient, *, project: str, request_id: str, stage: str, log_path: Path,
                 environ: Mapping[str, str], clock_ns: Callable[[], int] = time.time_ns) -> None:
        for value in (project, request_id, stage):
            if not SEGMENT.match(value):
                raise LokiError("project, request_id and stage must each be one bounded segment")
        self.client = client
        self.labels = {"project": project, "request_id": request_id, "stage": stage, "source": "github", "service_name": SERVICE_NAME}
        runner_os = str(environ.get("RUNNER_OS", "")).lower()
        if SEGMENT.match(runner_os):
            self.labels["os"] = runner_os
        self.step_name: str | None = None
        self.log_path = log_path
        self.values = scrub_values(environ)
        self.hold = max((len(v) for v in self.values), default=1) - 1
        self.raw_pos = 0
        self.identity: tuple[int, int] | None = None
        self.anchor = b""    # the last bytes read, to find the resume point in a replaced log
        self.skip_to_newline = False
        self.held = b""      # scrubbed bytes withheld against a split secret
        self.partial = b""   # emitted bytes of a line without its newline yet
        self.last_ts = 0
        self.clock_ns = clock_ns

    def _read_new(self, limit: int) -> bytes:
        if self.log_path.is_symlink() or not self.log_path.is_file():
            return b""
        with self.log_path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            identity = (info.st_dev, info.st_ino)
            if self.identity is not None and (identity != self.identity or info.st_size < self.raw_pos):
                self._resync(handle, info.st_size)
            self.identity = identity
            handle.seek(self.raw_pos)
            data = handle.read(limit)
        if self.skip_to_newline and data:
            # no anchor was found in the replaced log: drop the first partial line so a secret cut by the gap
            # can never start mid-value (held and partial were dropped with it)
            cut = data.find(b"\n")
            self.raw_pos += len(data)
            data = b"" if cut < 0 else data[cut + 1:]
            self.skip_to_newline = cut < 0
            self.anchor = data[-ANCHOR_BYTES:] if data else b""
            return data
        self.raw_pos += len(data)
        self.anchor = (self.anchor + data)[-ANCHOR_BYTES:]
        return data

    def _resync(self, handle, size: int) -> None:
        """The log was replaced (repository_log_capture.py compacts a log over its bound into a new file that keeps
        its startup prefix and the tail): resume right after the last bytes already read, found in the new file, so
        no line is lost or cut and a secret split by the swap is still held back; without a match continue at the
        end after dropping the first partial line."""
        handle.seek(0)
        data = handle.read()
        at = data.rfind(self.anchor) if len(self.anchor) >= MIN_ANCHOR_BYTES else -1
        if at >= 0:
            self.raw_pos = at + len(self.anchor)
            return
        self.raw_pos = size
        self.held = b""
        self.partial = b""
        self.skip_to_newline = bool(data) and not data.endswith(b"\n")
        self.anchor = b""

    def _lines(self, data: bytes, *, final: bool) -> list[str]:
        data = self.partial + data
        parts = data.split(b"\n")
        self.partial = b"" if final else parts.pop()
        if final and parts and parts[-1] == b"":
            parts.pop()
        lines: list[str] = []
        for part in parts:
            part = part.rstrip(b"\r")
            if not part:
                part = b" "
            for start in range(0, len(part), MAX_LINE_BYTES):
                lines.append(part[start:start + MAX_LINE_BYTES].decode("utf-8", "replace"))
        return lines

    def _push(self, lines: list[str]) -> bool:
        batch: list[tuple] = []
        size = 0
        for line in lines:
            self.last_ts = max(self.last_ts + 1, self.clock_ns())
            self.step_name = line_step(line) or self.step_name
            meta = {"level": line_level(line)}
            if self.step_name:
                meta["step"] = self.step_name
            batch.append((self.last_ts, line, meta))
            size += len(line.encode()) + len(self.step_name or "") * 2 + 120  # the line, its step twice (JSON escapes) and the framing
            if size >= MAX_BATCH_BYTES:
                self.client.push(self.labels, batch)
                batch, size = [], 0
        if batch:
            self.client.push(self.labels, batch)
        return bool(lines)

    def step(self, *, final: bool = False) -> bool:
        """Push newly safe lines; returns True when something was pushed."""
        wrote = False
        while True:
            new = self._read_new(READ_LIMIT_BYTES)
            at_end = len(new) < READ_LIMIT_BYTES
            if not new and not (final and (self.held or self.partial)):
                return wrote
            data = scrub(self.held + new, self.values)
            cut = len(data) if final and at_end else max(0, len(data) - self.hold)
            emit, self.held = data[:cut], data[cut:]
            if emit or (final and at_end):
                wrote = self._push(self._lines(emit, final=final and at_end)) or wrote
            if at_end:
                return wrote

    def finish(self) -> None:
        self.step(final=True)


def run_stream(streamer: LogStreamer, stop: threading.Event, *, interval: float = INTERVAL_SECONDS) -> int:
    try:
        while not stop.wait(interval):
            streamer.step()
        streamer.finish()
    except LokiError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def reachable(base_url: str, timeout: float = 8) -> bool:
    try:
        parsed = urllib.parse.urlsplit(transport_url(base_url))
    except LokiError:
        return False
    if not parsed.hostname:
        return False
    try:
        with socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)),
                                      timeout=timeout):
            return True
    except OSError:
        return False


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "stream"):
        command = sub.add_parser(name)
        command.add_argument("--loki-url", default=DEFAULT_URL)
        if name == "stream":
            command.add_argument("--repository", required=True)
            command.add_argument("--request-id", required=True)
            command.add_argument("--stage", required=True)
            command.add_argument("--log-path", required=True)
            command.add_argument("--stop-file", required=True)
            command.add_argument("--interval", type=float, default=INTERVAL_SECONDS)
            command.add_argument("--secrets-stdin", action="store_true",
                                 help="read the CI_SECRET_* values as one JSON object from stdin, so they are not in this process's environment")
    args = parser.parse_args(argv)
    try:
        push_url(args.loki_url)
    except LokiError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.command == "check":
        if not reachable(args.loki_url):
            print(f"Loki log push failed: {args.loki_url} is not reachable from this job "
                  "(private network not joined or Loki down)", file=sys.stderr)
            return 1
        return 0
    if args.command == "stream" and args.secrets_stdin:
        try:
            given = json.loads(sys.stdin.read())
            environ = {**environ, **{k: v for k, v in given.items() if k.startswith("CI_SECRET_") and isinstance(v, str)}}
        except (ValueError, AttributeError):
            print("Loki log push failed: the secret values on stdin are not a JSON object", file=sys.stderr)
            return 1
    try:
        streamer = LogStreamer(LokiClient(args.loki_url), project=args.repository.rsplit("/", 1)[-1],
                               request_id=args.request_id, stage=args.stage, log_path=Path(args.log_path),
                               environ=environ)
    except LokiError as exc:
        print(exc, file=sys.stderr)
        return 1
    stop = threading.Event()
    stop_file = Path(args.stop_file)

    def watch() -> None:
        while not stop.is_set():
            if stop_file.exists():
                stop.set()
            time.sleep(0.5)

    threading.Thread(target=watch, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    return run_stream(streamer, stop, interval=args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
