#!/usr/bin/env python3
"""Language family (swift or kotlin) of a source checkout for the generic quality entry (ci-workflows #1286).

Prints ``swift`` or ``kotlin`` from the files the checkout tracks (SwiftPM, Xcode or XcodeGen markers versus Gradle
settings or build files). A checkout with both families or neither is an error (exit 2): the quality entry never
guesses, and a repository does not choose its own analyzer.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

SWIFT = re.compile(r"(^|/)Package\.swift$|\.xcodeproj/project\.pbxproj$|(^|/)project\.yml$")
KOTLIN = re.compile(r"(^|/)(build|settings)\.gradle(\.kts)?$")


def detect(paths: list[str]) -> str:
    swift = any(SWIFT.search(path) for path in paths)
    kotlin = any(KOTLIN.search(path) for path in paths)
    if swift == kotlin:
        raise ValueError("cannot choose one language family: " + ("both swift and gradle markers" if swift else "no swift or gradle marker"))
    return "swift" if swift else "kotlin"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=".")
    args = parser.parse_args(argv)
    listing = subprocess.run(["git", "-C", args.source, "ls-files"], capture_output=True, text=True, check=False)
    if listing.returncode != 0:
        print("quality: git ls-files failed in the source checkout", file=sys.stderr)
        return 2
    try:
        print(detect(listing.stdout.splitlines()))
    except ValueError as error:
        print(f"quality: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
