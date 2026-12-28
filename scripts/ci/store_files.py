#!/usr/bin/env python3
"""Upload the pictures of a project's store information (Agent State NS-56.6): store_files.py LIST.json | -

For the client of Agent State, which runs it with the key of the bucket in this process alone. LIST.json (``-``: standard
input) is ``{"project", "store", "field", "files": [{"id", "path", "sha256"}]}``. Each file is written to
``store/<project>/<store>/<field>/<file name>`` only when there is none: a picture is never replaced, a new picture is a
new file. The same bytes under the name are no failure. One file that fails does not stop the others.

The last line printed is ``{"results": [{"id", "ok", "why"?}]}``. Exit 0 when the list could be worked through; nothing
printed holds an address, a bucket name or a key.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screenshots_bucket import SHA_HEADER, Bucket, UploadError  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")


def upload(bucket: Bucket, folder: str, item: dict) -> None:
    """One file; ValueError, OSError or UploadError says why it is not in the bucket."""
    path = Path(item["path"])
    if not NAME.fullmatch(path.name):
        raise ValueError("a file name of letters, digits, dot, dash and underscore, at most 128")
    body = path.read_bytes()
    if not body.startswith(PNG):
        raise ValueError("not a PNG picture")
    sha256 = hashlib.sha256(body).hexdigest()
    if sha256 != item["sha256"]:
        raise ValueError("the file changed since it was named")
    key = f"{folder}/{path.name}"
    if bucket.write(key, body, "image/png", None, {SHA_HEADER: sha256}) == "written":
        return
    # There is one already, or the answer was lost: what the bucket holds says which.
    held = bucket.head(key, True)
    if held is None:
        raise ValueError("not written")
    if held.get(SHA_HEADER) != sha256:
        raise ValueError("another picture has this name: a new picture is a new file")


def work(listed: dict, environ) -> dict:
    parts = [listed["project"], listed["store"], listed["field"]]
    if not all(NAME.fullmatch(part) for part in parts):
        raise UploadError("the project, store or field is not a folder name")
    bucket, folder, results = Bucket(environ), "/".join(["store", *parts]), []
    for item in listed["files"]:
        try:
            upload(bucket, folder, item)
            results.append({"id": item["id"], "ok": True})
        except (ValueError, OSError, UploadError) as error:
            why = error.strerror if isinstance(error, OSError) else str(error)
            results.append({"id": item["id"], "ok": False, "why": why})
    return {"results": results}


def main(argv: list, environ=os.environ) -> int:
    try:
        listed = json.loads(sys.stdin.read() if argv[0] == "-" else Path(argv[0]).read_text(encoding="utf-8"))
        out = work(listed, environ)
    except UploadError as error:
        print(f"store upload failed: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(f"store upload failed: the list cannot be read ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
