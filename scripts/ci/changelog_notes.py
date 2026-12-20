#!/usr/bin/env python3
"""Read, check and promote a project's CHANGELOG.md (convention: docs/ci-conventions/changelog.md).

Commands (all take --changelog PATH, default CHANGELOG.md; text goes to stdout, problems to stderr with exit 1):

  notes     --version V [--build B] [--limit 4000]   the tester notes of one release (TestFlight "What to Test")
  notes     --unreleased                              the notes of `## Unreleased` (a manual, untagged build)
  whats-new --version V [--limit 4000]                the store "What's New" of a version: every section of V
  promote   --version V [--build B]                   move `## Unreleased` under `## V (B)`, leave a new empty `## Unreleased`
  check                                               validate the whole file

Missing or empty notes are an error, never an empty result. Nothing here reads a network or a secret.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys

LIMIT = 4000  # App Store Connect "What to Test" and "What's New"
GROUPS = ("Added", "Changed", "Fixed")
HEADING = re.compile(r"^##\s+(?P<title>.+?)\s*$")
VERSION_TITLE = re.compile(
    r"^\[?(?P<version>\d+(?:\.\d+){1,3})\]?(?:\s*\((?P<build>[A-Za-z0-9][A-Za-z0-9._+-]*)\))?(?:\s+[-–]\s+\S.*)?$")
GROUP_HEADING = re.compile(r"^###\s+(?P<name>.+?)\s*$")
BULLET = re.compile(r"^[-*]\s+(?P<text>\S.*)$")
COMMENT = re.compile(r"<!--.*?-->", re.S)

# Content rules (owner, Dec 2026): entries are for people, not issue titles or internal tracking.
ISSUE_REF = re.compile(r"(?:#\d+|\b(?:issue|pr|pull request)s?\s*\d+)", re.I)
PREFIX = re.compile(r"^\s*(?:docs?|ci|test|tests|chore|refactor|build|style|perf|lint)(?:\([^)]*\))?\s*:", re.I)
PRICE = re.compile(r"[$€£]\s?\d|\d\s?(?:usd|eur|gbp)\b|\bprice[sd]?\b|\bpricing\b", re.I)
TOPICS = re.compile(
    r"\b(?:docs?|documentation|readme|changelog|store copy|store listing|website|review notes|unit tests?|tests?|"
    r"testing|ci|lint|refactor(?:ing|ed)?|screenshots?|release process|build script|tooling)\b", re.I)


class ChangelogError(Exception):
    pass


@dataclass
class Section:
    title: str
    version: str | None
    build: str | None
    start: int  # index of the heading line
    end: int = 0  # index after the last line of the section
    groups: dict[str, list[str]] = field(default_factory=dict)


def parse(text: str) -> list[Section]:
    lines = COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text).splitlines()
    sections: list[Section] = []
    group = None
    for index, line in enumerate(lines):
        heading = HEADING.match(line)
        if heading:
            title = heading.group("title")
            if title.lower() == "unreleased":
                section = Section("Unreleased", None, None, index)
            else:
                match = VERSION_TITLE.match(title)
                if not match:
                    raise ChangelogError(f"line {index + 1}: section heading must be '## Unreleased', "
                                         f"'## <version>' or '## <version> (<build>)'")
                section = Section(title, match.group("version"), match.group("build"), index)
            if sections:
                sections[-1].end = index
            sections.append(section)
            group = None
            continue
        if not sections:
            continue  # title and introduction above the first section
        stripped = line.strip()
        if not stripped:
            continue
        named = GROUP_HEADING.match(line)
        if named:
            group = named.group("name")
            if group not in GROUPS:
                raise ChangelogError(f"line {index + 1}: group must be one of {', '.join(GROUPS)}, got '{group}'")
            sections[-1].groups.setdefault(group, [])
            continue
        bullet = BULLET.match(line)
        if bullet:
            if group is None:
                raise ChangelogError(f"line {index + 1}: a bullet must sit under '### Added', '### Changed' or '### Fixed'")
            sections[-1].groups[group].append(bullet.group("text").strip())
        elif line[:1] in (" ", "\t") and group and sections[-1].groups[group]:
            sections[-1].groups[group][-1] += " " + stripped  # continuation of the previous bullet
        else:
            raise ChangelogError(f"line {index + 1}: a section holds only group headings and '-' bullets")
    if sections:
        sections[-1].end = len(lines)
    seen = set()
    for section in sections:
        key = (section.version, section.build)
        if key in seen:
            raise ChangelogError(f"duplicate section '{section.title}'")
        seen.add(key)
    return sections


def check_entry(entry: str) -> list[str]:
    problems = []
    if ISSUE_REF.search(entry):
        problems.append("names an issue or pull request number")
    if PREFIX.match(entry):
        problems.append("starts with an internal type prefix (docs:, ci:, test:, ...)")
    if PRICE.search(entry):
        problems.append("mentions a price")
    topic = TOPICS.search(entry)
    if topic:
        problems.append(f"is about '{topic.group(0)}', which is not a product change users notice")
    return problems


def entries(section: Section) -> list[tuple[str, str]]:
    return [(group, entry) for group in GROUPS for entry in section.groups.get(group, [])]


def validated(section: Section) -> Section:
    found = entries(section)
    if not found:
        raise ChangelogError(f"section '{section.title}' has no entries: a release with nothing a user would notice "
                             f"has no notes and does not ship")
    counts: dict[str, int] = {}
    for group, entry in found:
        counts[group] = counts.get(group, 0) + 1
        problems = check_entry(entry)
        if problems:  # the text is not quoted: logs may be shared
            raise ChangelogError(f"section '{section.title}': {group} entry {counts[group]} {'; '.join(problems)}")
    return section


def render(sections: list[Section], limit: int = LIMIT) -> tuple[str, bool]:
    """Plain text for App Store Connect: group name, then '• ' lines. Cut at a whole line when over the limit."""
    out: list[str] = []
    for group in GROUPS:
        items = [entry for section in sections for entry in section.groups.get(group, [])]
        items = list(dict.fromkeys(items))
        if items:
            out.append(group)
            out.extend(f"• {item}" for item in items)
            out.append("")
    lines = out[:-1] if out else out
    text, cut = "\n".join(lines), False
    while len(text) > limit and lines:
        lines.pop()
        while lines and (not lines[-1] or lines[-1] in GROUPS):
            lines.pop()
        text, cut = "\n".join(lines), True
    if not text:
        raise ChangelogError("notes do not fit the limit")
    return text, cut


def load(path: Path) -> list[Section]:
    if not path.is_file() or path.is_symlink():
        raise ChangelogError(f"{path} not found: add a CHANGELOG.md (docs/ci-conventions/changelog.md in ci-workflows)")
    return parse(path.read_text(encoding="utf-8"))


def release_section(sections: list[Section], version: str, build: str | None) -> Section:
    if build:
        exact = [s for s in sections if s.version == version and s.build == build]
        plain = [s for s in sections if s.version == version and s.build is None]
        found = exact or plain
        label = f"{version} ({build})"
    else:
        found = [s for s in sections if s.version == version]
        label = version
    if not found:
        raise ChangelogError(f"no section '## {label}' in CHANGELOG.md: write the notes before tagging the release")
    return found[0]


def notes(path: Path, version: str | None, build: str | None, limit: int = LIMIT) -> tuple[str, bool]:
    sections = load(path)
    if version:
        section = release_section(sections, version, build)
    else:
        found = [s for s in sections if s.title == "Unreleased"]
        if not found:
            raise ChangelogError("no section '## Unreleased' in CHANGELOG.md")
        section = found[0]
    return render([validated(section)], limit)


def whats_new(path: Path, version: str, limit: int = LIMIT) -> tuple[str, bool]:
    found = [s for s in load(path) if s.version == version]
    if not found:
        raise ChangelogError(f"no section for version {version} in CHANGELOG.md")
    for section in found:
        validated(section)
    return render(found, limit)


def promote(path: Path, version: str, build: str = "") -> bool:
    """Move the Unreleased entries under '## version (build)'. Returns False when it was already done (no change)."""
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", version) or (build and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", build)):
        raise ChangelogError("version or build is not valid")
    label = f"{version} ({build})" if build else version
    text = path.read_text(encoding="utf-8") if path.is_file() and not path.is_symlink() else None
    if text is None:
        raise ChangelogError(f"{path} not found")
    sections = parse(text)
    unreleased = [s for s in sections if s.title == "Unreleased"]
    if len(unreleased) != 1:
        raise ChangelogError("CHANGELOG.md needs exactly one '## Unreleased' section")
    head = unreleased[0]
    existing = [s for s in sections if s.version == version and s.build == (build or None)]
    if not entries(head):
        if existing:
            validated(existing[0])
            return False
        raise ChangelogError("'## Unreleased' has no entries: a release with nothing a user would notice does not ship; "
                             "the implementers add entries with their changes")
    if existing:
        raise ChangelogError(f"section '## {label}' already exists and Unreleased has entries")
    validated(head)
    lines = text.splitlines()
    body: list[str] = []
    for group in GROUPS:
        if head.groups.get(group):
            body += ["", f"### {group}", ""] + [f"- {entry}" for entry in head.groups[group]]
    rebuilt = lines[:head.start] + ["## Unreleased", "", f"## {label}", *body, ""] + lines[head.end:]
    new = "\n".join(rebuilt).rstrip("\n") + "\n"
    new = re.sub(r"\n{3,}", "\n\n", new)
    path.write_text(new, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("notes", "whats-new", "promote", "check"))
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--version", default="")
    parser.add_argument("--build", default="")
    parser.add_argument("--unreleased", action="store_true")
    parser.add_argument("--limit", type=int, default=LIMIT)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            for section in load(args.changelog):
                if section.title != "Unreleased" or entries(section):
                    validated(section)
            return 0
        if args.command == "promote":
            if not args.version:
                raise ChangelogError("promote needs --version (and --build when the release has one)")
            changed = promote(args.changelog, args.version, args.build)
            print("changelog: promoted Unreleased" if changed else "changelog: already promoted", file=sys.stderr)
            return 0
        if args.command == "whats-new":
            if not args.version:
                raise ChangelogError("whats-new needs --version")
            text, cut = whats_new(args.changelog, args.version, args.limit)
        else:
            if bool(args.version) == args.unreleased:
                raise ChangelogError("notes needs exactly one of --version or --unreleased")
            text, cut = notes(args.changelog, args.version or None, args.build or None, args.limit)
        if cut:
            print(f"changelog: notes exceed {args.limit} characters; cut at a whole line", file=sys.stderr)
        print(text)
        return 0
    except ChangelogError as error:
        print(f"changelog: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
