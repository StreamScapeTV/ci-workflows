#!/usr/bin/env python3
"""The list of the code behind each screen (Agent State NS-59.1), the same for every technology, and what a change
between two commits touches of it: screen_code.py OLD NEW, in the checkout.

A list is ``{"version": 1, "commit": ..., "routes": {route: ["file#name", ...]}, "lines": {"file#name": [first, last]}}``;
``lines`` holds every declaration of a file some screen uses. ``functions``, where an adapter knows them, is
{route: [{control, class, function, file}]} (NS-59.7, docs/convention-ci.md). The comparison prints
``{"routes": {route: [what changed]}, "removed_routes": [...], "unused": [...]}``, ``unused``: changed files and
declarations no screen uses.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def write(file: Path, commit: str, routes: dict, lines: dict, functions: dict | None = None) -> None:
    """``routes``: route to the ids it uses; ``lines``: every known declaration, cut here to the files in use."""
    used = {name.split("#")[0] for names in routes.values() for name in names}
    document = {"version": 1, "commit": commit,
                "routes": {route: sorted(names) for route, names in sorted(routes.items())},
                "lines": {name: span for name, span in sorted(lines.items()) if name.split("#")[0] in used}}
    if functions is not None:
        document["functions"] = functions
    file.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")


def git(*arguments: str) -> str:
    return subprocess.run(["git", "-c", "core.quotePath=false", *arguments], check=True, capture_output=True,
                          text=True, errors="replace").stdout


def changed_lines(old: str, new: str, file: str) -> tuple[list, list]:
    """(the line numbers of ``old`` that went or changed, those of ``new`` that came or changed)."""
    before, after = [], []
    for line in git("diff", "-U0", "--no-renames", "--no-ext-diff", old, new, "--", f":(top,literal){file}").splitlines():
        if found := HUNK.match(line):
            start, count, new_start, new_count = (int(part) if part is not None else 1 for part in found.groups())
            before += range(start, start + count)
            after += range(new_start, new_start + new_count)
    return before, after


def declarations_at(lines: dict, file: str, numbers: list) -> set:
    """The innermost declarations of ``file`` that hold one of these lines."""
    own = [(span, name) for name, span in lines.items() if name.split("#")[0] == file]
    found = set()
    for number in numbers:
        holding = [(span[1] - span[0], name) for span, name in own if span[0] <= number <= span[1]]
        if holding:
            smallest = min(size for size, _ in holding)
            found |= {name for size, name in holding if size == smallest}
    return found


def compare(old: dict, new: dict, files: list, changed=changed_lines) -> dict:
    touched, unused = set(), []
    used = {name for document in (old, new) for names in document["routes"].values() for name in names}
    for file in files:
        before, after = changed(old["commit"], new["commit"], file)
        here = declarations_at(old["lines"], file, before) | declarations_at(new["lines"], file, after)
        touched |= here
        if not here & used:
            unused.append(file)
        else:
            unused += sorted(here - used)
    routes = {}
    for route, names in new["routes"].items():
        was = old["routes"].get(route)
        why = (touched & set(names)) | (touched & set(was or []))
        if was is None:
            why.add("new route")
        else:
            # What the screen uses is not what it was, also where no changed line says so (the screen list changed).
            why |= set(was) ^ set(names)
        if why:
            routes[route] = sorted(why)
    return {"routes": routes, "removed_routes": sorted(set(old["routes"]) - set(new["routes"])), "unused": unused}


def main(argv: list) -> int:
    if len(argv) != 2:
        print("usage: screen_code.py OLD NEW", file=sys.stderr)
        return 64
    old, new = (json.loads(Path(file).read_text(encoding="utf-8")) for file in argv)
    files = [name for name in git("diff", "--name-only", "-z", "--no-renames", old["commit"], new["commit"]).split("\0")
             if name]
    print(json.dumps(compare(old, new, files), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
