#!/usr/bin/env python3
"""What a CI job's log hides (Agent State NS-37.12): the literal secret values of the job, and nothing else.

The one module that holds the forms of a value and the replacement; the log shipper (loki_stream.py, which filters a
stage's log before Alloy sees it), the release log (ci_run_stage.py) and ci_scrub_log.py call it. Values come from
``CI_SECRET_*`` variables and from the register, the file named by ``CI_LOG_SECRETS_FILE``: one JSON string per line.
There is no rule for how a secret looks. Colour codes and control characters are taken out before the comparison.

    log_redact.py init              make the register under RUNNER_TEMP and name it in GITHUB_ENV (a job's first step)
    log_redact.py register [--basic USER]   add the value on standard input (with its Basic header for USER)
    log_redact.py collect           the CI_SECRET_* variables as one JSON object, for the shipper's standard input
    log_redact.py check             fail when the register cannot be read

No message of this module holds a value or the name of one.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Iterable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_lines import escape  # noqa: E402

REGISTER = "CI_LOG_SECRETS_FILE"
PREFIX = "CI_SECRET_"
MASK = b"[REDACTED]"
WORD_BELOW = 4  # a shorter value or line is replaced only where it stands as a word of its own
ANSI = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)")
CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # tab and the line ends stay
CHUNK = 1 << 20
# Where report_lines.py cut a field (its end quote follows) or a line: before the redactor saw it, perhaps within a value.
CUT = re.compile(rb' \[cut\](?="|\r?\n?$)')
# The Basic headers the setup makes from what it is given: (user variables or a fixed user, token variables).
BASIC = (((), "x-access-token", ("SOURCE_TOKEN",)),
         (("REGISTRY_USERNAME", "REGISTRY_WRITE_USERNAME"), "", ("REGISTRY_TOKEN", "REGISTRY_READ_TOKEN")),
         (("DOCKERHUB_USERNAME",), "", ("DOCKERHUB_READ_TOKEN",)))


class RedactError(RuntimeError):
    """The values of the job cannot be obtained: nothing may be sent."""


def basic(user: str, token: str) -> str:
    return base64.b64encode(f"{user}:{token}".encode()).decode()


def values_from(environ: Mapping[str, str]) -> list[str]:
    """The CI_SECRET_* values, and the Basic headers made from them."""
    given = {name[len(PREFIX):]: value for name, value in environ.items() if name.startswith(PREFIX) and value}
    values = list(given.values())
    for user_names, fixed, token_names in BASIC:
        users = [fixed] if fixed else [given[name] for name in user_names if name in given]
        values += [basic(user, given[name]) for user in users for name in token_names if name in given]
    return values


def plain(data: bytes) -> bytes:
    return CONTROL.sub(b"", ANSI.sub(b"", data))


def forms(value: str) -> list[tuple[bytes, bool]]:
    """Every text that stands for the value, each with whether it counts only as a word of its own."""
    value = plain(value.encode("utf-8", "replace")).decode("utf-8", "replace")
    found: dict[bytes, bool] = {}

    def add(source: str, texts: Iterable[str]) -> None:
        word = len(source) < WORD_BELOW
        for text in texts:
            needle = text.encode("utf-8", "replace")
            if needle.strip():
                found[needle] = found.get(needle, True) and word

    def escaped(text: str) -> list[str]:  # as it is, in JSON, in a report line
        return [text, json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1], escape(text)]

    for whole in {value, value.replace("\r\n", "\n"), value.strip()}:
        raw = whole.encode("utf-8", "replace")
        padded = [base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()]
        add(whole, escaped(whole) + [urllib.parse.quote(raw, safe=""), urllib.parse.quote(raw, safe="!*'()")]
            + padded + [text.rstrip("=") for text in padded])
    lines = value.splitlines()
    if len(lines) > 1:
        for line in (line.strip() for line in lines):
            # a short line of punctuation alone ("{", "},") is no secret and no word
            if len(line) >= WORD_BELOW or any(c.isalnum() for c in line):
                add(line, escaped(line))
    return list(found.items())


def cut_value(data: bytes, end: int, needle: bytes) -> int:
    """Where the start of ``needle``, at least WORD_BELOW of it, is what stands before ``end``; -1 when it is not."""
    head = needle[:WORD_BELOW]
    at = data.find(head, max(0, end - len(needle) + 1), end)
    while at != -1:
        if needle.startswith(data[at:end]):
            return at
        at = data.find(head, at + 1, end)
    return -1


def replace(data: bytes, needles: Iterable[tuple[bytes, bool]]) -> tuple[bytes, int]:
    """``data`` with every place a needle stands replaced; places that touch or overlap are one replacement."""
    spans = []
    cuts = [mark.start() for mark in CUT.finditer(data)]
    for needle, word in needles:
        if not word:  # a value cut short by the report: its first part stands before the mark
            spans += [(at, end) for end in cuts if (at := cut_value(data, end, needle)) != -1]
        start = data.find(needle)
        while start != -1:
            end = start + len(needle)
            if not word or not (data[max(start - 1, 0):start].isalnum() or data[end:end + 1].isalnum()):
                spans.append((start, end))
            start = data.find(needle, start + 1)
    if not spans:
        return data, 0
    spans.sort()
    merged = [list(spans[0])]
    for start, end in spans[1:]:
        if start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, last = [], 0
    for start, end in merged:
        out += [data[last:start], MASK]
        last = end
    return b"".join(out + [data[last:]]), len(merged)


def read_register(path: str) -> list[str]:
    for attempt in range(10):
        try:
            data = Path(path).read_bytes()
        except OSError:
            raise RedactError("the register of secrets cannot be read") from None
        if not data or data.endswith(b"\n"):
            break
        time.sleep(0.05)  # a line that is being written
    try:
        if data and not data.endswith(b"\n"):
            raise ValueError
        values = [json.loads(line) for line in data.decode("utf-8").split("\n") if line.strip()]
        if not all(isinstance(value, str) for value in values):
            raise ValueError
    except ValueError:
        raise RedactError("the register of secrets is malformed") from None
    return values


class Redactor:
    """The job's values, those registered while it runs included (``refresh``)."""

    def __init__(self, values: Iterable[str], register_path: str = ""):
        self.values = list(values)
        self.path = register_path
        self.registered: list[str] | None = None
        self.needles: list[tuple[bytes, bool]] = []
        self._build([])

    def _build(self, registered: list[str]) -> None:
        self.registered = registered
        needles: dict[bytes, bool] = {}
        for value in self.values + registered:
            for needle, word in forms(value):
                needles[needle] = needles.get(needle, True) and word
        self.needles = list(needles.items())

    def refresh(self) -> None:
        if self.path:
            registered = read_register(self.path)
            if registered != self.registered:
                self._build(registered)

    def __call__(self, data: bytes) -> bytes:
        """Text of whole lines, ready to be sent."""
        return replace(plain(data), self.needles)[0]


class LineFilter:
    """Copies the lines a growing file gets to ``target``, redacted: only whole lines, so a value that arrives in two
    writes is found. ``target`` is what the shipper reads; the source is never sent."""

    def __init__(self, source: Path, target: Path, redactor: Redactor):
        self.source, self.target, self.redactor = source, target, redactor
        self.offset = 0
        self.held = b""

    def prepare(self) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.target.write_bytes(b"")
        self.target.chmod(0o600)

    def pump(self, final: bool = False) -> None:
        """Every whole line written so far; with ``final`` the last one too, ended or not."""
        try:
            size = self.source.stat().st_size
        except FileNotFoundError:
            return
        if size < self.offset:  # emptied: read it again
            self.offset, self.held = 0, b""
        with self.source.open("rb") as stream, self.target.open("ab") as out:
            stream.seek(self.offset)
            while self.offset < size:
                chunk = stream.read(min(CHUNK, size - self.offset))
                if not chunk:
                    break
                self.offset += len(chunk)
                data = self.held + chunk
                cut = data.rfind(b"\n") + 1
                self.held = data[cut:]
                if cut:
                    self._send(out, data[:cut])
            if final and self.held:
                self._send(out, self.held + b"\n")
                self.held = b""

    def _send(self, out, lines: bytes) -> None:
        self.redactor.refresh()  # after the read: a value is registered before its first use
        out.write(b"".join(self.redactor(line) for line in lines.splitlines(keepends=True)))


def register(value: str, environ: Mapping[str, str] | None = None) -> None:
    """Add a value made while the job runs, before its first use. Without the register variable it does nothing."""
    path = (os.environ if environ is None else environ).get(REGISTER)
    if not path or not value:
        return
    handle = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))  # never created here
    try:
        os.write(handle, (json.dumps(value) + "\n").encode())
    finally:
        os.close(handle)


def init(environ: Mapping[str, str]) -> None:
    path = Path(environ["RUNNER_TEMP"]) / "ci-work" / "log-secrets"
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    with open(environ["GITHUB_ENV"], "a", encoding="utf-8") as out:
        out.write(f"{REGISTER}={path}\n")


def main(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="log_redact.py")
    parser.add_argument("command", choices=("init", "register", "collect", "check"))
    parser.add_argument("--basic", default="", help="register: also the Basic header of this user and the value")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init(environ)
        elif args.command == "register":
            value = sys.stdin.read()
            register(value, environ)
            if args.basic and value:
                register(basic(args.basic, value), environ)
        else:
            if environ.get(REGISTER):
                read_register(environ[REGISTER])
            if args.command == "collect":
                print(json.dumps({name: value for name, value in environ.items() if name.startswith(PREFIX) and value}))
    except (RedactError, OSError, KeyError) as error:
        print(f"log redaction: {error if isinstance(error, RedactError) else 'the register of secrets cannot be written or read'}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
