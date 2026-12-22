#!/usr/bin/env python3
"""The project kind of a checkout (docs/convention-ci.md section 2).

``ci_kind.py detect <dir>`` prints one kind. Only tracked files at the repository root count. Agent State's project
setting ``ci_kind`` wins over detection (``resolve``); detection fails with "set ci_kind" when two kinds of the same
priority match.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

KINDS = ("flutter", "xcode", "swiftpm", "gradle", "dotnet", "node", "python")
NODE_LOCKFILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock")


class KindError(Exception):
    pass


def root_files(source: Path) -> set:
    """Tracked root entries: files, and the first path part of tracked files in subdirectories (e.g. App.xcodeproj)."""
    raw = subprocess.run(["git", "-C", str(source), "ls-files", "-z"], capture_output=True, check=True).stdout
    return {item.decode().split("/", 1)[0] for item in raw.split(b"\0") if item}


def _matches(names: set) -> list:
    """Every priority level that matches, as a list of sets of kinds (first level first)."""
    apple = [n for n in names if n.endswith((".xcworkspace", ".xcodeproj"))]
    workspaces = [n for n in apple if n.endswith(".xcworkspace")]
    levels = [
        {"flutter"} if "pubspec.yaml" in names else set(),
        {"xcode"} if len(workspaces) == 1 or (not workspaces and len(apple) == 1) else set(),
        {"swiftpm"} if "Package.swift" in names else set(),
        {"gradle"} if "gradlew" in names and ({"build.gradle", "build.gradle.kts", "settings.gradle",
                                               "settings.gradle.kts"} & names) else set(),
        ({"dotnet"} if any(n.endswith((".sln", ".slnx", ".csproj")) for n in names) else set())
        | ({"node"} if "package.json" in names and any(lock in names for lock in NODE_LOCKFILES) else set()),
        {"python"} if "pyproject.toml" in names or any(n.startswith("requirements") and n.endswith(".txt") for n in names)
        else set(),
    ]
    return [level for level in levels if level]


def detect(source: Path) -> str:
    levels = _matches(root_files(source))
    if not levels:
        raise KindError("no project kind detected: set ci_kind in Agent State (one of " + ", ".join(KINDS) + ")")
    first = levels[0]
    if len(first) > 1:
        raise KindError(f"several project kinds match ({', '.join(sorted(first))}): set ci_kind in Agent State")
    return next(iter(first))


def resolve(source: Path, kind: str = "") -> str:
    """Agent State's ci_kind when given, else detection."""
    if kind:
        if kind not in KINDS:
            raise KindError(f"unknown ci_kind {kind!r}: one of " + ", ".join(KINDS))
        return kind
    return detect(source)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] != "detect":
        print("usage: ci_kind.py detect <dir>", file=sys.stderr)
        return 2
    try:
        print(detect(Path(argv[1])))
    except KindError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
