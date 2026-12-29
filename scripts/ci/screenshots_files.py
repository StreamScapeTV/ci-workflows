#!/usr/bin/env python3
"""Upload pictures that were taken on a machine (Agent State NS-55.16): screenshots_files.py LIST.json | -

For the client of Agent State, which runs it with the key of the bucket in this process alone. LIST.json (``-``: standard input) is
``{"project": P, "issue": KEY?, "files": [{"id", "path", "sha256", "device", "route"?, "state"?, "step"?, "action",
"appearance", "takes_place"?, "commit", "committed_at"}]}``. A file with ``takes_place`` true (a passed step; Agent State
says which) goes to the name of the CI picture, any other to that of a walker's (NS-55.3, ``__walk``). Both go by
the publishing of the CI pictures (NS-55.14): one of an earlier commit never replaces a later one; ``commit``
"unknown" with an empty ``committed_at`` is the earliest. One file that fails does not stop the others. With
AGENT_STATE_URL, AGENT_STATE_KEY and CI_SCREENSHOT_JOB the pictures that are in the bucket are reported once.

The last line printed is ``{"results": [{"id", "ok", "key"?, "newer"?, "why"?}], "report": null | "why"}``. Exit 0 when
the list could be worked through; nothing printed holds an address, a bucket name or a key.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import screenshots_names as names  # noqa: E402
import screenshots_upload as upload  # noqa: E402
from screenshots_publish import Folder, Picture  # noqa: E402
from screenshots_state import State, StateError  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"


def picture_of(item: dict, previous: str) -> tuple[str, Picture]:
    """The name and the bytes of one file; ValueError says why it cannot be one."""
    facts = {"route": item.get("route") or None, "state": item.get("state") or None, "step": item.get("step"),
             "action": item.get("action") or "page", "appearance": item.get("appearance") or "light"}
    passed = item.get("takes_place") is True
    name = names.picture_name(**facts, walk=not passed)
    if passed and not facts["route"]:
        raise ValueError(f"a picture that takes the place of the project's needs a route: {name}")
    names.check_key(f"{previous}/{name}", facts["route"] or "")
    body = Path(item["path"]).read_bytes()
    if not body.startswith(PNG):
        raise ValueError("not a PNG picture")
    if hashlib.sha256(body).hexdigest() != item["sha256"]:
        raise ValueError("the file changed since it was named")
    return name, Picture(body, facts, "walk")


def publish(bucket, project: str, issue: str, device: str, commit: str, committed_at: str, items: list) -> dict:
    """The items of one device and commit: id to result."""
    current, previous = upload.folders(project, device, issue)
    folder = Folder(bucket, current, previous, {"project": project, "device": device}, commit, committed_at)
    results, pictures, ids = {}, {}, {}
    try:
        index = folder.read()[0]
        for item in items:
            try:
                name, picture = picture_of(item, previous)
                if name in pictures:
                    raise ValueError(f"one name for two pictures: {name}")
                upload.removals({name: picture}, set(), False)(index)  # the name is of another picture
            except (ValueError, OSError, upload.UploadError) as error:
                why = error.strerror if isinstance(error, OSError) else str(error)
                results[item["id"]] = {"ok": False, "why": why}
                continue
            pictures[name], ids[name] = picture, item["id"]
        outcome = folder.publish(pictures, lambda _index: []) if pictures else None
    except upload.UploadError as error:
        return {i["id"]: results.get(i["id"], {"ok": False, "why": str(error)}) for i in items}
    for name, ident in ids.items():
        key = f"{current}/{name}"
        if name in outcome.uploaded:
            results[ident] = {"ok": True, "key": key, "sha256": pictures[name].sha256,
                              "size": len(pictures[name].body), **pictures[name].facts}
        elif name in outcome.later:
            results[ident] = {"ok": True, "newer": True, "key": key, "sha256": pictures[name].sha256,
                              "size": len(pictures[name].body), **pictures[name].facts}
        else:
            results[ident] = {"ok": False, "why": outcome.failed.get(name, "not written")}
    return results


def work(listed: dict, environ) -> dict:
    """Every file, then the one report."""
    project, issue = upload.project_name(listed["project"], ""), upload.issue_key(listed.get("issue") or "", "")
    bucket = upload.Bucket(environ)
    groups: dict = {}
    for item in listed["files"]:
        if item["device"] not in names.DEVICES:
            groups.setdefault(None, []).append(item)
        else:
            groups.setdefault((item["device"], item["commit"], item["committed_at"]), []).append(item)
    results = {i["id"]: {"ok": False, "why": f"{i['device']} is not a device"} for i in groups.pop(None, [])}
    # The earlier commit first, so that of two builds in one list the later one stays.
    for (device, commit, committed_at), items in sorted(groups.items(), key=lambda g: (g[0][0], g[0][2])):
        results.update(publish(bucket, project, issue, device, commit, committed_at, items))
    pictures = []
    for item in listed["files"]:
        done = results[item["id"]]
        if done["ok"]:
            facts = {k: done[k] for k in ("key", "sha256", "size", "route", "state", "step", "action", "appearance")}
            # An Agent State that knows no ``takes_place`` refuses a field it does not know, so it gets no ``source``.
            pictures.append({**facts, "device": item["device"], "path": item["path"], "build": item["commit"],
                             **({"source": "walk"} if "takes_place" in item else {}),
                             **({"newer": True} if done.get("newer") else {})})
    failed = None
    state = State.from_env(environ)
    if state and pictures:
        try:
            counted = upload.stock(bucket, project)
            state.report({"pictures": pictures, **({"stock": counted} if counted else {})})
        except StateError as error:
            failed = str(error)
    return {"results": [{"id": i["id"], **{k: v for k, v in results[i["id"]].items() if k in ("ok", "key", "newer", "why")}}
                        for i in listed["files"]], "report": failed}


def main(argv: list, environ=os.environ) -> int:
    try:
        listed = json.loads(sys.stdin.read() if argv[0] == "-" else Path(argv[0]).read_text(encoding="utf-8"))
        out = work(listed, environ)
    except upload.UploadError as error:
        print(f"screenshots upload failed: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(f"screenshots upload failed: the list cannot be read ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
