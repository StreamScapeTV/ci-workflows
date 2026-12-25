#!/usr/bin/env python3
"""Fails a package test run that executed no test (Agent State NS-50.17): xcodebuild ends with 0 then.

    tests_ran.py RESULT [--each]     on standard input "PACKAGE<tab>TEST TARGET" lines (package_workspace.py)

The whole run must have executed a test; with --each (a request that named packages) every package of the lines must.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import report_readers  # noqa: E402


def main(argv: list) -> int:
    targets = [line.split("\t") for line in sys.stdin.read().splitlines() if line]
    try:
        ran = report_readers.executed(Path(argv[0]))
    except Exception as error:  # any shape a result may have: never take it for a run
        print(f"what the package tests ran cannot be read ({type(error).__name__}: {error})")
        return 1
    if "--each" in argv:
        idle = [package for package in dict.fromkeys(package for package, _ in targets)
                if not any(ran.get(target) for owner, target in targets if owner == package)]
    else:
        idle = [] if any(ran.values()) else ["the whole suite"]
    for package in idle:
        print(f"no test ran in {package}")
    return 1 if idle else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
