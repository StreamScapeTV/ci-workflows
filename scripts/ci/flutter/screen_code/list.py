#!/usr/bin/env python3
"""Which classes and functions each screen of a Flutter project uses (Agent State NS-59.2): list.py OUT, in the
project's folder; the format and the comparison of two lists are ``scripts/ci/screen_code.py``.

The routes are the app's screen list (``draw.py --list``, without the states), else the paths the code declares; those
named in the screen list of sources too. ``--routes FILE`` takes the screens from a file of ``--list`` instead, and
``--target`` asks for another target than ``ios``; ``--controls FILE``, the file a scan wrote (NS-55.12), adds the
controls the scan found and the code does not show. ``reader/`` reads the code with Dart's analyzer; ``routes.py``
joins routes and declarations. Every route without a source is a line ``FAIL <route>: ...`` and the exit code is then 1.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent.parent), str(HERE.parent / "screenshots"), str(HERE)]
import draw  # noqa: E402
import routes as matching  # noqa: E402
import screen_code  # noqa: E402

# What a project says where the code cannot show the link: {"routes": {route or pattern with *: [source]},
# "all": [source], "data": [source]}; a source is file#name or a file, from the repository's root.
SOURCES = Path("tools/screenshots/sources.json")


def read_code(root: str, flutter: str, dart: str) -> dict:
    """What ``reader/`` finds in the repository; the checkout is touched only by a ``pub get`` it needs."""
    if not draw.current(Path("."), flutter):
        subprocess.run([flutter, "pub", "get"], check=True, stdout=sys.stderr)
    with tempfile.TemporaryDirectory() as folder:
        reader, found = Path(folder, "reader"), Path(folder, "code.json")
        shutil.copytree(HERE / "reader", reader, ignore=shutil.ignore_patterns(".dart_tool", "pubspec.lock"))
        subprocess.run([dart, "pub", "get"], cwd=reader, check=True, stdout=sys.stderr)
        subprocess.run([dart, "run", "bin/read.dart", root, str(found)], cwd=reader, check=True, stdout=sys.stderr)
        return json.loads(found.read_text(encoding="utf-8"))


def screens_of(file: str, target: str) -> list:
    """The routes of the app's own screen list; none when the project has no drawing."""
    if file:
        listed = json.loads(Path(file).read_text(encoding="utf-8"))
    elif draw.APP.is_file():
        done = subprocess.run([sys.executable, str(HERE.parent / "screenshots/draw.py"), "--list", target], check=True,
                              stdout=subprocess.PIPE, text=True)
        listed = json.loads(done.stdout)
    else:
        return []
    return sorted({screen["route"] for screen in listed})


def scanned_controls(file: str) -> dict:
    """{route: the names of its controls} of every device of a scan's file."""
    found = {}
    if file:
        for device in json.loads(Path(file).read_text(encoding="utf-8"))["devices"].values():
            for route in device["routes"]:
                found.setdefault(route["route"], set()).update(entry["control"] for entry in route["controls"])
    return found


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="list.py")
    parser.add_argument("out", type=Path)
    parser.add_argument("--routes", default="")
    parser.add_argument("--target", default="ios")
    parser.add_argument("--controls", default="")
    options = parser.parse_args(argv)
    root = screen_code.git("rev-parse", "--show-toplevel").strip()
    sources = json.loads(SOURCES.read_text(encoding="utf-8")) if SOURCES.is_file() else {}
    flutter, dart = (shutil.which(name) or name for name in ("flutter", "dart"))
    code = read_code(root, flutter, dart)
    used, problems = matching.uses_of(code, screens_of(options.routes, options.target), sources)
    functions = matching.functions_of(code, used, scanned_controls(options.controls))
    screen_code.write(options.out, screen_code.git("rev-parse", "HEAD").strip(), used,
                      {name: node["lines"] for name, node in code["nodes"].items()}, functions)
    for line in problems:
        print(f"FAIL {line}", flush=True)
    entries = [entry for listed in functions.values() for entry in listed]
    found = {(entry["file"], entry["class"], entry["function"]) for entry in entries if "function" in entry}
    unknown = {(entry["control"], entry["unknown"]) for entry in entries if "unknown" in entry}
    print(f"screen code: {len(used)} routes, {len(problems)} problems, {len(found)} functions, "
          f"{len(unknown)} unknown", flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
