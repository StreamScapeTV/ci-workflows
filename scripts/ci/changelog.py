#!/usr/bin/env python3
"""Promote a project's CHANGELOG.md at release time and read the release notes (docs/ci-conventions/changelog.md).

  promote --version X.Y.Z [--date YYYY-MM-DD] [--notes-out PATH]
      Rename `## [Unreleased]` to `## [X.Y.Z] - date`, leave a new empty `## [Unreleased]` above it, and write the
      section body (the release notes) to PATH.
  notes --version X.Y.Z
      Print the body of `## [X.Y.Z]` (the release notes of an already prepared release).

Options for both: --file PATH (default CHANGELOG.md).

The changelog never decides whether a release happens. A missing file, a file that is not in the Keep a Changelog
shape, no Unreleased section, an empty one, or a version that is already there: one `changelog: ...` notice on stdout
and exit 0, with nothing changed and no notes written. Nothing here reads the network or a secret, and no text of the
file is printed.
"""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import re
import sys

VERSION = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")
HEADING = re.compile(r"^##[ \t]+(?P<title>\S.*?)[ \t]*$")
UNRELEASED = re.compile(r"^\[?unreleased\]?$", re.I)
LINK_REFERENCE = re.compile(r"^\[[^\]]+\]:[ \t]*\S")
COMMENT = re.compile(r"<!--.*?-->", re.S)
MAX_BYTES = 1_000_000


class NoOp(Exception):
    """The changelog has nothing to promote or read; the release goes on."""


def sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """(title, heading index, end index) of every `## ` section outside a fenced code block."""
    found, fenced = [], False
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = None if fenced else HEADING.match(line)
        if match:
            if found:
                found[-1] = (*found[-1][:2], index)
            found.append((match.group("title"), index, len(lines)))
    return found


def body_of(lines: list[str], heading: int, end: int) -> list[str]:
    body = lines[heading + 1:end]
    while body and (not body[-1].strip() or LINK_REFERENCE.match(body[-1])):  # link references close the file
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    return body


def has_content(body: list[str]) -> bool:
    text = COMMENT.sub("", "\n".join(body))
    return any(line.strip() and not line.lstrip().startswith("#") for line in text.splitlines())


def read(path: Path) -> tuple[str, list[str]]:
    if not path.is_file() or path.is_symlink():
        raise NoOp(f"{path} not found")
    if path.stat().st_size > MAX_BYTES:
        raise NoOp(f"{path} is not a changelog this step understands (too large)")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise NoOp(f"{path} is not readable text")
    return text, text.split("\n")


def find(lines: list[str], match) -> list[tuple[str, int, int]]:
    return [section for section in sections(lines) if match(section[0])]


def version_title(version: str):
    return lambda title: re.fullmatch(rf"\[?{re.escape(version)}\]?(?:[ \t]+[-–][ \t]+\S.*)?", title) is not None


def promote(path: Path, version: str, date: str) -> str:
    """Rewrite the file; return the release notes. Raises NoOp when there is nothing to promote."""
    _, lines = read(path)
    unreleased = find(lines, UNRELEASED.match)
    if not unreleased:
        raise NoOp("no '## [Unreleased]' section")
    if len(unreleased) > 1:
        raise NoOp("more than one '## [Unreleased]' section, so the file is not in a format this step understands")
    _, heading, end = unreleased[0]
    body = body_of(lines, heading, end)
    if not has_content(body):
        raise NoOp("'## [Unreleased]' is empty")
    if find(lines, version_title(version)):
        raise NoOp(f"a section for {version} already exists")
    notes = "\n".join(COMMENT.sub("", "\n".join(body)).strip("\n").splitlines()).strip("\n")
    rewritten = [*lines[:heading], "## [Unreleased]", "", f"## [{version}] - {date}", "", *body, "",
                 *lines[end:]]
    path.write_text("\n".join(rewritten).rstrip("\n") + "\n", encoding="utf-8")
    return notes + "\n"


def notes(path: Path, version: str) -> str:
    _, lines = read(path)
    found = find(lines, version_title(version))
    if not found:
        raise NoOp(f"no section for {version}")
    body = body_of(lines, found[0][1], found[0][2])
    if not has_content(body):
        raise NoOp(f"the section for {version} is empty")
    return "\n".join(COMMENT.sub("", "\n".join(body)).strip("\n").splitlines()).strip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("promote", "notes"))
    parser.add_argument("--file", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--date", default="")
    parser.add_argument("--notes-out", type=Path)
    args = parser.parse_args(argv)
    try:
        if not VERSION.fullmatch(args.version):
            raise NoOp("the release version is not X.Y.Z, so the changelog is left alone")
        date = args.date or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise NoOp("the date is not YYYY-MM-DD, so the changelog is left alone")
        if args.command == "promote":
            result = promote(args.file, args.version, date)
            if args.notes_out:
                args.notes_out.write_text(result, encoding="utf-8")
            print(f"changelog: promoted Unreleased to {args.version} ({date}); {len(result.splitlines())} lines of release notes")
        else:
            sys.stdout.write(notes(args.file, args.version))
    except NoOp as reason:
        print(f"changelog: {reason}; nothing to do")
    except OSError as error:  # a changelog problem must never fail a release
        print(f"changelog: {error.__class__.__name__}; nothing to do")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
