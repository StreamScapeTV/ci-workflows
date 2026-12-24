#!/usr/bin/env python3
"""The tool of a package.json script that has a report (Agent State NS-37.7): the script is one command that begins with
eslint, jest, vitest or node --test. Prints eslint, jest, vitest or node; nothing for any other script.

    node_report_tool.py <script name> [package.json]
"""
from __future__ import annotations

import json
import shlex
import sys


def tool_of(script: str) -> str:
    if any(mark in script for mark in ("\n", "`", "$(")):
        return ""
    lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return ""
    if not words or any(word and set(word) <= set("();<>|&") for word in words):
        return ""  # several commands, or a redirection
    if words[0] in ("eslint", "jest", "vitest"):
        return words[0]
    # a script with reporters of its own is left as it is: node needs as many destinations as reporters
    own = any(word.startswith("--test-reporter") for word in words)
    return "node" if words[0] == "node" and "--test" in words and not own else ""


def main(argv: list[str]) -> int:
    try:
        with open(argv[1] if len(argv) > 1 else "package.json", encoding="utf-8") as handle:
            script = json.load(handle)["scripts"][argv[0]]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    print(tool_of(str(script)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
