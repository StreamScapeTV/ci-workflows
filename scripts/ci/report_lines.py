#!/usr/bin/env python3
"""Report lines (Agent State NS-37.6 to 37.8): the one reader of the reports the tools write.

    report_lines.py <format> <report>... [--tool NAME] [--strict]
    report_lines.py line <error|warn> [--rule R | --test T] [--file F] [--line N] <message>
    report_lines.py failed <tool> <name> <message>      a script without a report of its own failed: one failed test

Formats: junit, trx, xcresult, sarif, eslint, jest (Vitest too), flutter-test, dart-analyze, dart-format,
dotnet-format, android-lint, swift-format. Every report given is part of one report: one logfmt line per failed test, error and
warning, then one ``level=info report=...`` line with the numbers. The lines go to the file ``CI_REPORT_FILE``, else to
the output. A report that is missing or cannot be read is said on standard error and the exit code is 1; a stage script
keeps the exit code of its tool whatever happens here. ``--strict``: the tool fails for every finding (dart analyze
--fatal-infos). Files are written relative to the checkout (the Git top level of the current folder).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_readers import READERS, finding, inside, numbers  # noqa: E402

LIMIT = 1000  # errors, and warnings, of one report
NAME_CHARS, MSG_CHARS = 256, 500
CUT = " [cut]"
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|#x1B\[[0-9;]*m")  # the last: pytest's XML
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t"}


# ===== the line


def clean(text: str) -> str:
    text = ANSI.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n")
    return CONTROL.sub("", text).strip()


def escape(text: str) -> str:
    return "".join(ESCAPES.get(c, c) for c in text)


def quoted(text: str, limit: int) -> str:
    """The value between quotes, at most ``limit`` characters as written: cut at a space, never inside an escape."""
    pieces = [ESCAPES.get(c, c) for c in clean(text)]
    if sum(map(len, pieces)) > limit:
        kept, size = [], 0
        for piece in pieces:
            if size + len(piece) > limit - len(CUT):
                break
            kept.append(piece)
            size += len(piece)
        spaces = [i for i, piece in enumerate(kept) if piece == " "]
        pieces = (kept[:spaces[-1]] if spaces else kept) + [CUT]
    return '"' + "".join(pieces) + '"'


def line_of(item: dict) -> str:
    parts = [f"level={item['level']}"]
    for key in ("test", "rule", "file"):
        if item.get(key):
            parts.append(f"{key}={quoted(item[key], NAME_CHARS)}")
    if isinstance(item.get("line"), int) and item["line"] > 0:
        parts.append(f"line={item['line']}")
    parts.append(f"msg={quoted(item['msg'], MSG_CHARS)}")
    return " ".join(parts)


# ===== the program


def report(args) -> tuple[list, int]:
    """The lines of the reports given, and the exit code."""
    found, tests, read = [], None, 0
    for name in args.reports:
        try:
            more, counted = READERS[args.format](Path(name), args)
        except Exception as error:  # any shape a tool may leave: say so, never guess
            print(f"report: {name} cannot be read ({type(error).__name__}: {error})", file=sys.stderr)
            continue
        read += 1
        found += more
        if counted:
            tests = {key: (tests or numbers())[key] + counted[key] for key in counted}
    if not read:
        print(f"report: no {args.tool or args.format} report (the tool ended without one)", file=sys.stderr)
        return [], 1
    lines, totals = [], {"error": 0, "warn": 0}
    for item in found:
        totals[item["level"]] += 1
        if totals[item["level"]] <= LIMIT:
            lines.append(line_of(item))
    last = f"level=info report={quoted(args.tool or args.format, NAME_CHARS)}"
    last += f" errors={totals['error']} warnings={totals['warn']}"
    if tests:
        last += "".join(f" {key}={value}" for key, value in tests.items())
    return lines + [last], 0 if read == len(args.reports) else 1


def write(lines: list) -> None:
    data = "".join(line + "\n" for line in lines).encode("utf-8", "replace")
    target = os.environ.get("CI_REPORT_FILE")
    if not target:
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return
    with open(target, "ab") as handle:
        handle.write(data)


def checkout_root() -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return Path.cwd()
    return Path(out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else os.getcwd())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="format", required=True)
    one = sub.add_parser("line", help="one finding")
    one.add_argument("level", choices=["error", "warn"])
    one.add_argument("message")
    which = one.add_mutually_exclusive_group()
    which.add_argument("--rule")
    which.add_argument("--test")
    one.add_argument("--file")
    one.add_argument("--line", type=int)
    failed = sub.add_parser("failed", help="a failed script, counted as one failed test")
    failed.add_argument("tool", help="the name in the last line")
    failed.add_argument("name", help="the name of the failed test")
    failed.add_argument("message")
    for name in READERS:
        read = sub.add_parser(name)
        read.add_argument("reports", nargs="*")
        read.add_argument("--tool", help="the name in the last line (else the format)")
        read.add_argument("--strict", action="store_true", help="the tool fails for every finding")
    args = parser.parse_args(argv)
    args.root = checkout_root()
    if args.format == "line":
        write([line_of(finding(args.level, args.message, args.test, args.rule, inside(args.file, args.root), args.line))])
        return 0
    if args.format == "failed":
        write([line_of(finding("error", args.message, args.name)),
               f"level=info report={quoted(args.tool, NAME_CHARS)} errors=1 warnings=0 tests=1 passed=0 failed=1 skipped=0"])
        return 0
    lines, code = report(args)
    write(lines)
    return code


if __name__ == "__main__":
    sys.exit(main())
