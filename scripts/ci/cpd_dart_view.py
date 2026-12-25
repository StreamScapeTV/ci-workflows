#!/usr/bin/env python3
"""The view of the Dart files PMD CPD reads (docs/convention-ci.md, "Quality stage").

PMD's Dart lexer stops at valid code inside a string's ``${…}`` (``${pair.$1}``, a ``{…}`` literal, a ``'…$'``) and
then leaves the whole file out of the comparison. CPD compares a string as one token, so here every string that
interpolates becomes a string of its own hash on the same lines: equal strings stay equal, no line moves. The
repository is not touched.

``cpd_dart_view.py <file list> <folder>`` copies the list's ``*.dart`` files that way into the folder and prints the
list for CPD: the copies, and every other file as it was.
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

# What can hide a quote or a brace: comments and string openers (and the braces themselves).
_OPENER = re.compile(r"""//[^\n]*|/\*|(?:(?<![\w$])r)?(?:'''|\"""|'|")|[{}]""")
_COMMENT = re.compile(r"/\*|\*/")


def _comment_end(text: str, start: int) -> int:
    depth = 0
    for mark in _COMMENT.finditer(text, start):  # block comments nest in Dart
        depth += 1 if mark[0] == "/*" else -1
        if not depth:
            return mark.end()
    return len(text)


def _string_end(text: str, start: int, opener: str) -> int | None:
    """The index after the literal that opens at ``start``; None when it is not closed."""
    raw, quote = opener[0] == "r", opener.lstrip("r")
    i = start + len(opener)
    while i < len(text):
        if text.startswith(quote, i):
            return i + len(quote)
        if not raw and text[i] == "\\":
            i += 2
        elif not raw and text.startswith("${", i):
            i = _code_end(text, i + 2)
        else:
            i += 1
    return None


def _code_end(text: str, i: int) -> int:
    """The index after the ``}`` that closes the interpolation whose code starts at ``i``."""
    depth = 0
    while found := _OPENER.search(text, i):
        mark, i = found[0], found.end()
        if mark == "{":
            depth += 1
        elif mark == "}":
            if not depth:
                return i
            depth -= 1
        elif mark == "/*":
            i = _comment_end(text, found.start())
        elif not mark.startswith("//"):
            i = _string_end(text, found.start(), mark) or len(text)
    return len(text)


def view(text: str) -> str:
    out, kept, i = [], 0, 0
    while found := _OPENER.search(text, i):
        mark, start, i = found[0], found.start(), found.end()
        if mark == "/*":
            i = _comment_end(text, start)
        elif mark[-1] in "'\"":
            end = _string_end(text, start, mark)
            if end is None:
                break  # left as it is: CPD says what it cannot read
            literal, i = text[start:end], end
            if mark[0] != "r" and "$" in literal:
                lines = literal.count("\n")
                quote = "'''" if lines else "'"
                digest = hashlib.sha256(literal.replace("\r", "").encode("utf-8", "surrogateescape")).hexdigest()
                out += [text[kept:start], quote, digest[:16], "\n" * lines, quote]
                kept = end
    return "".join(out) + text[kept:]


def main(files: str, folder: str) -> None:
    for name in Path(files).read_text(encoding="utf-8", errors="surrogateescape").split("\n"):
        if name.endswith(".dart") and Path(name).is_file():
            copy = Path(folder) / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            code = Path(name).read_bytes().decode("utf-8", "surrogateescape")
            copy.write_bytes(view(code).encode("utf-8", "surrogateescape"))
            name = str(copy)
        if name:
            sys.stdout.buffer.write((name + "\n").encode("utf-8", "surrogateescape"))


if __name__ == "__main__":
    main(*sys.argv[1:])
