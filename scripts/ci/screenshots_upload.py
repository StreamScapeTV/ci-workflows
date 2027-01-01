#!/usr/bin/env python3
"""Upload the pictures of a screenshots run to the bucket (Agent State NS-55.3 and 55.4).

    screenshots_upload.py OUT_DIR [--whole] [--project P] [--commit SHA] [--issue KEY]
    screenshots_upload.py --check [--project P]

``OUT_DIR/<device>/<route>.png`` goes to ``screenshots/<project>/<device>/`` under its name of NS-55.3
(screenshots_names.picture_name); the picture that was there goes to the same path below
``screenshots-previous/`` first, and ``screenshots/<project>/<device>/index.json`` names for each picture the commit and
its time, when it was uploaded, its sha256 and size, its route, state, step, action, appearance and source. ``--whole``: the
run drew every screen, so the pictures of screens it did not draw are moved to ``screenshots-previous/``. A device without
a picture in OUT_DIR is not touched. Other jobs may publish at the same time (screenshots_publish.py): for each picture
the later commit wins. A picture that cannot be uploaded is named on a ``FAIL`` line and fails the run.

The pictures of an issue (--issue, else ``screenshot_issue`` of CI_OPTIONS_JSON) lie below
``screenshots/<project>/issues/<KEY>/<device>/``, their index.json and the copy before (``previous/``) beside them. They
never replace those of the integration branch, and --whole moves nothing there.

``--check`` writes one small object below each of the two folders, reads it, copies it and deletes both, so a key that
may not do this is known before a long drawing.

The bucket holds other things too (logs, releases): every key written, copied or deleted here begins with
``screenshots/`` or ``screenshots-previous/``, and nothing is ever listed. The bucket and its key are the transport ones:
S3_ENDPOINT, S3_BUCKET, S3_REGION (else us-east-1), S3_GITHUB_TRANSPORT_ACCESS_KEY and S3_GITHUB_TRANSPORT_SECRET_KEY;
none of them is printed.
The commit's time is that of the checkout's commit (else --committed-at).
The project is --project, else ``project`` of CI_OPTIONS_JSON, else the name of the origin repository.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import screenshots_names as names  # noqa: E402
from screenshots_bucket import CURRENT, PREVIOUS, Bucket, UploadError, sign  # noqa: E402,F401
from screenshots_publish import Folder, Outcome, Picture, now, source_of  # noqa: E402

DEVICES = names.DEVICES
NAME = re.compile(r"(?!\.)[A-Za-z0-9_.-]+")
ISSUE = re.compile(r"(?!\.)[A-Za-z0-9_.#-]{1,64}")
FACTS = ("route", "state", "step", "action", "appearance")


@dataclass
class Uploaded:
    """What an upload did: a report entry for each picture that is in the bucket, a line for each that failed."""

    pictures: list = field(default_factory=list)
    failed: list = field(default_factory=list)


def pictures_of(folder: Path) -> dict:
    """The pictures of one device: route file to local file. A name that is no route fails."""
    found = {}
    for file in sorted(folder.rglob("*.png")):
        route = file.relative_to(folder).as_posix()
        if file.is_symlink() or not names.is_picture(route):
            raise UploadError(f"{folder.name}/{route} is not the path of a route")
        found[route] = file
    return found


def folders(project: str, device: str, issue: str) -> tuple[str, str]:
    """The folder of the newest pictures of a device and that of the ones before."""
    if issue:
        current = f"{CURRENT}/{project}/issues/{issue}/{device}"
        return current, f"{current}/previous"
    return f"{CURRENT}/{project}/{device}", f"{PREVIOUS}/{project}/{device}"


def named(device: str, files: dict, steps: list, previous: str, appearances: list | None = None) -> tuple[dict, set]:
    """Every name of one device before anything is uploaded: name to Picture, and the names of before that a new one
    replaces: its file's name, for the picture of a step without actions the same one without the step number, and for
    one that several steps share those with their numbers. Two different pictures with one name stop the upload."""
    pictures, sources, before, told = {}, {}, set(), set()
    plain = {s.get("step") for s in steps if not s.get("actions")}
    for file, local in files.items():
        body = local.read_bytes()
        described = names.described(file, steps, device)
        if appearances is not None and described[0]["appearance"] not in appearances:
            print(f"screenshots: {device}/{file} is left out, the job does not draw this appearance")
            continue
        shared = []
        if described[0]["step"] is None:
            shared = sorted({s["step"] for s in names.steps_showing(described[0], steps, device)})
        if len(shared) > 1 and (place := (described[0]["route"], described[0]["state"])) not in told:
            told.add(place)
            print(f"screenshots: {device}: steps {', '.join(map(str, shared))} share the picture of "
                  f"{names.written(*place)}, so it belongs to none; each needs `actions` with a `shot` "
                  "(after a `scroll` for a part further down)")
        for facts in described:
            try:
                name = names.picture_name(**facts) if names.NAMES_OF_NS_55_3 else file
                names.check_key(f"{previous}/{name}", facts["route"])
            except ValueError as error:
                raise UploadError(f"{device}/{file}: {error}") from None
            if name in pictures and (pictures[name].body != body or pictures[name].facts != facts):
                raise UploadError(f"one name for two pictures: {device}/{sources[name]} and {device}/{file}")
            if names.is_cut(name):
                print(f"screenshots: the route in the name of {device}/{name} is cut, the folders keep it whole")
            pictures[name], sources[name] = Picture(body, facts), file
            if name != file:
                before.add(file)
            if names.NAMES_OF_NS_55_3 and facts["step"] in plain - {None}:
                before.add(names.picture_name(**{**facts, "step": None}))
            if names.NAMES_OF_NS_55_3 and len(shared) > 1:
                before.update(names.picture_name(**{**facts, "step": number}) for number in shared)
    return pictures, before - set(pictures)


def appearance_of(name: str, entry: dict) -> str:
    return entry.get("appearance") or names.facts_in(name, {})["appearance"]


def removals(pictures: dict, before: set, whole: bool, appearances: list | None = None, held=None):
    """What the index of now says is gone: after a run of every screen all it did not draw, else only old names. A
    walker's picture stays, also one of a passed step, and so does one of an appearance the run did not draw, and one of an unfinished step
    (``held(name, entry)``) unless a new picture replaces it."""
    def gone(index: dict) -> list:
        for name, picture in pictures.items():
            entry = index["pictures"].get(name) or {}
            other = [f for f in FACTS if names.NAMES_OF_NS_55_3 and f in entry and entry[f] != picture.facts[f]]
            if other:
                raise UploadError(f"one name for two pictures: {name} is in the index with another {', '.join(other)} "
                                  f"({', '.join(str(entry[f]) for f in other)})")
        known = {*index["pictures"], *index["claims"]}
        kept = {n for n in known if source_of(n, index["pictures"].get(n) or index["claims"].get(n)) == "walk"
                or appearances is not None
                and appearance_of(n, index["pictures"].get(n) or {}) not in appearances}
        if held:
            kept |= {n for n in known - before if held(n, index["pictures"].get(n) or {})}
        return sorted(n for n in ((known - kept) if whole else known & before) if n not in pictures and names.is_picture(n))
    return gone


def newest(bucket, project: str) -> dict | None:
    """The index of each device folder of the project, as device to entries; those of issues are not among them. None
    when an index cannot be read: then nothing is said."""
    found = {}
    try:
        for device in DEVICES:
            current, previous = folders(project, device, "")
            found[device] = Folder(bucket, current, previous, {}, "", "").read()[0]["pictures"]
    except UploadError as error:
        print(f"screenshots: the pictures were not counted: {error}")
        return None
    return found


def stock(bucket, project: str, indexes: dict | None = None) -> dict | None:
    """The pictures the project has in the bucket now, by device and appearance (NS-55.13). ``indexes``: what ``newest``
    has read already."""
    at = now()
    indexes = newest(bucket, project) if indexes is None else indexes
    if indexes is None:
        return None
    devices: dict = {}
    for device, entries in indexes.items():
        for entry in entries.values():
            look = entry.get("appearance") if entry.get("appearance") in ("light", "dark") else "other"
            counts = devices.setdefault(device, {})
            counts[look] = counts.get(look, 0) + 1
    return {"at": at, "devices": devices}


def upload_device(bucket, project: str, device: str, files: dict, commit: str, committed_at: str, whole: bool,
                  issue: str, steps: list, appearances: list | None, done: Uploaded, held=None) -> Outcome:
    current, previous = folders(project, device, issue)
    pictures, before = named(device, files, steps, previous, appearances)
    folder = Folder(bucket, current, previous, {"project": project, "device": device}, commit, committed_at)
    outcome = folder.publish(pictures, removals(pictures, before, whole and not issue, appearances, held))
    done.pictures += [{"key": f"{current}/{n}", "sha256": pictures[n].sha256, "size": len(pictures[n].body),
                       "device": device, **pictures[n].facts, "source": pictures[n].source} for n in outcome.uploaded]
    done.failed += [f"{device}/{n}: {why}" for n, why in outcome.failed.items()]
    return outcome


def check(project: str, environ) -> None:
    """Write, read, copy and delete one small object of our own; UploadError says what is refused."""
    bucket, name, body = Bucket(environ), f"{project}/.check/{uuid.uuid4().hex}.txt", b"screenshots check"
    current, previous = f"{CURRENT}/{name}", f"{PREVIOUS}/{name}"
    bucket.put(current, body, "text/plain")
    try:
        if bucket.call("GET", current) != body:
            raise UploadError(f"GET {current}: not what was written")
        bucket.copy(current, previous, True)
        bucket.call("DELETE", previous)
    finally:
        bucket.call("DELETE", current)


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def project_name(given: str, options: str) -> str:
    try:
        named = given or str(json.loads(options or "{}").get("project") or "")
    except (ValueError, AttributeError):
        named = given
    name = named or re.split(r"[/:]", git("remote", "get-url", "origin").rstrip("/"))[-1].removesuffix(".git")
    if not NAME.fullmatch(name):
        raise UploadError("the project has no name that can be a folder; pass --project")
    return name


def issue_key(given: str, options: str) -> str:
    """The issue the pictures belong to; empty for those of the integration branch."""
    try:
        key = given or str(json.loads(options or "{}").get("screenshot_issue") or "")
    except (ValueError, AttributeError):
        raise UploadError("CI_OPTIONS_JSON cannot be read") from None
    if key and not ISSUE.fullmatch(key):
        raise UploadError("the issue has no key that can be a folder")
    return key


def steps_of(options: str) -> list:
    try:
        return [s for s in json.loads(options or "{}").get("screenshot_steps") or [] if isinstance(s, dict)]
    except (ValueError, AttributeError, TypeError):
        raise UploadError("CI_OPTIONS_JSON cannot be read") from None


def utc(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def commit_time(commit: str) -> str:
    """The commit's time in UTC, as the index holds it."""
    seconds = git("show", "-s", "--format=%ct", commit)
    if not seconds.isdigit():
        raise UploadError("the commit's time is not known: run this in a checkout that has it, or pass --committed-at")
    return utc(datetime.datetime.fromtimestamp(int(seconds), datetime.timezone.utc))


def upload(out: Path, project: str, commit: str, whole: bool, environ, issue: str = "", committed_at: str = "",
           steps: list | None = None, devices: list | None = None, appearances: list | None = None,
           done: Uploaded | None = None, held=None) -> int:
    """Upload every device of ``out``, those of ``devices`` and ``appearances`` alone when given; the number of pictures
    that were uploaded, each also noted in ``done``. UploadError when one failed."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise UploadError("no commit: run this in the checkout the pictures were drawn from")
    drawn, done = {}, done or Uploaded()
    for folder in sorted(p for p in out.iterdir() if p.is_dir()):
        if folder.name not in DEVICES:
            raise UploadError(f"{folder.name} is not a device (NS-55.3)")
        if devices is not None and folder.name not in devices:
            print(f"screenshots: {folder.name} is left out, the job does not draw this device")
        elif found := pictures_of(folder):
            drawn[folder.name] = found
    if not drawn:
        print("screenshots: no picture was drawn, nothing to upload")
        return 0
    committed_at = committed_at or commit_time(commit)
    bucket, uploaded, failed = Bucket(environ), 0, []
    for device, files in drawn.items():
        outcome = upload_device(bucket, project, device, files, commit, committed_at, whole, issue, steps or [],
                                appearances, done, held)
        uploaded += len(outcome.uploaded)
        print(f"screenshots: {len(outcome.uploaded)} pictures uploaded to {folders(project, device, issue)[0]}/")
        for name in outcome.later:
            print(f"screenshots: {device}/{name} is left out, a later commit has it")
        for name in outcome.lost:
            print(f"screenshots: {device}/{name} was removed while another job wrote it; it is missing again")
        for name, why in outcome.failed.items():
            print(f"FAIL upload {device}/{name}: {why}", flush=True)
            failed.append(f"{device}/{name} ({why})")
    if failed:
        raise UploadError(f"{len(failed)} pictures were not uploaded: {', '.join(failed)}")
    return uploaded


def main(argv: list[str] | None = None, environ=os.environ) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--whole", action="store_true")
    parser.add_argument("--project", default="")
    parser.add_argument("--commit", default="")
    parser.add_argument("--committed-at", default="", help="the commit's time, ISO 8601 with its zone")
    parser.add_argument("--issue", default="")
    args = parser.parse_args(argv)
    if args.check == bool(args.out):
        parser.error("give OUT_DIR or --check")
    committed_at = ""
    if args.committed_at:
        try:
            moment = datetime.datetime.fromisoformat(args.committed_at.replace("Z", "+00:00"))
        except ValueError:
            parser.error("--committed-at is not a time")
        if not moment.tzinfo:
            parser.error("--committed-at has no zone")
        committed_at = utc(moment)
    try:
        options = environ.get("CI_OPTIONS_JSON", "")
        if args.check:
            check(project_name(args.project, options), environ)
            print("screenshots: the bucket takes, gives, copies and deletes")
            return 0
        upload(args.out, project_name(args.project, options), args.commit or git("rev-parse", "HEAD"), args.whole, environ,
               issue_key(args.issue, options), committed_at, steps_of(options))
    except UploadError as error:
        print(f"screenshots upload failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
