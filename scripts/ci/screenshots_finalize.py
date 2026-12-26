#!/usr/bin/env python3
"""The pictures of a finalized issue (Agent State NS-55.19): screenshots_finalize.py JOB.json | -

For the client of Agent State, which runs it with the key of the bucket in this process alone. JOB.json (``-``: standard
input) is ``{"project": P, "issue": KEY, "closed_at": TIME, "head": SHA?, "commit": SHA?, "committed_at": TIME?}``: ``head``
is the candidate, ``commit`` and ``committed_at`` the merge commit and its time, both absent without a merge.

Each picture of the merged candidate in ``screenshots/<project>/issues/<KEY>/<device>/`` is published under the same name
into ``screenshots/<project>/<device>/`` (NS-55.14: the later commit wins, the one before goes to
``screenshots-previous/``). Then the folder of the issue goes, its index last. A picture goes only when it is in its place
or a later one is there; a picture drawn after ``closed_at``, because the issue was opened again, stays. Nothing is
listed: the index names every picture, and ``previous/`` holds its copy under the same name. Running it again does what is
left. Nothing outside the folder of the issue is deleted.

With AGENT_STATE_URL, AGENT_STATE_KEY and CI_SCREENSHOT_JOB the number of pictures the project has is reported.
The last line is ``{"placed": n, "removed": n, "failed": [why, ...], "report": null | "why"}``. Exit 1 when something is
left to do; nothing printed holds an address, a bucket name or a key.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import screenshots_names as names_of  # noqa: E402
import screenshots_upload as upload  # noqa: E402
from screenshots_publish import Folder, Picture  # noqa: E402
from screenshots_state import State, StateError  # noqa: E402


def moment(value) -> datetime.datetime:
    """A time of the index or of Agent State; one that cannot be read is the earliest of all."""
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.timezone.utc)


class Placing(Folder):
    """Publishing into the folder of the project, where a run again must not lose the picture before: an object that
    holds these bytes already is not copied over it. An old entry without a commit time is later when it was drawn
    after the merge."""

    pictures: dict = {}

    def later(self, record) -> bool:
        if isinstance(record, dict) and "committed_at" not in record and record.get("at"):
            return moment(record["at"]) > moment(self.committed_at)
        return super().later(record)

    def publish(self, pictures: dict, removals=lambda _index: []):
        self.pictures = pictures
        return super().publish(pictures, removals)

    def keep(self, name: str, old: dict, entry: dict | None) -> bool:
        return self.pictures[name].holds(old) or super().keep(name, old, entry)


class Issue:
    """The folder of one issue for one device."""

    def __init__(self, bucket, job: dict, device: str) -> None:
        self.bucket, self.job, self.device = bucket, job, device
        self.current, self.previous = upload.folders(job["project"], device, job["issue"])
        self.folder = Folder(bucket, self.current, self.previous, {"project": job["project"], "device": device}, "", "")
        self.index, self.etag = self.folder.read()[:2]
        self.failed: list = []

    def candidate(self, name: str) -> bool:
        """A picture of the merged candidate, as its entry, or the claim of a job that died before its entry, says."""
        entry, claim = self.index["pictures"].get(name) or {}, self.index["claims"].get(name) or {}
        claimed = claim.get("commit") == self.job["head"] and not claim.get("remove")
        return bool(self.job["commit"]) and (entry.get("commit") == self.job["head"] or claimed)

    def facts(self, name: str) -> dict | None:
        """Those of the candidate's entry; of a claim alone, those its name gives."""
        entry = self.index["pictures"].get(name) or {}
        return entry if entry.get("commit") == self.job["head"] else names_of.facts_of(name)

    def drawn_later(self, name: str, index: dict) -> bool:
        """Drawn, or about to be, after the issue was closed: it was opened again."""
        closed, head = moment(self.job["closed_at"]), self.job["head"]
        entry, claim = index["pictures"].get(name), index["claims"].get(name)
        return bool(entry and entry.get("commit") != head and moment(entry.get("at")) > closed
                    or claim and claim.get("commit") != head and moment(claim.get("committed_at")) > closed)

    def placed(self, folder: Folder, name: str, picture: Picture, index: dict) -> bool:
        """The picture, or one of a later commit, is in the folder of the project."""
        entry = index["pictures"].get(name)
        if not entry:
            return False
        same = entry.get("commit") == folder.commit and entry.get("sha256") == picture.sha256
        return (same or folder.later(entry)) and self.bucket.head(f"{folder.current}/{name}", True) is not None

    def take(self, name: str, facts: dict) -> Picture | None:
        key = f"{self.current}/{name}"
        if self.bucket.head(key, False) is None:
            return None
        body = self.bucket.call("GET", key)
        entry = self.index["pictures"].get(name) or {}
        claim = self.index["claims"].get(name) or {}
        # Another commit's job may have written over the object, or the candidate's job may have died before it wrote
        # over that of an earlier one: these bytes are then not the candidate's.
        entry_bytes = entry.get("sha256") == hashlib.sha256(body).hexdigest()
        if claim.get("commit") == self.job["head"]:
            if entry and entry.get("commit") != self.job["head"] and entry_bytes:
                return None
        elif claim and not entry_bytes:
            return None
        return Picture(body, {fact: facts.get(fact) for fact in upload.FACTS})

    def place(self, names: list) -> tuple[set, int]:
        """(the names that may go, how many were placed now)."""
        current, previous = upload.folders(self.job["project"], self.device, "")
        folder = Placing(self.bucket, current, previous, {"project": self.job["project"], "device": self.device},
                         self.job["commit"], self.job["committed_at"])
        main = folder.read()[0]
        done, pictures = set(), {}
        for name in names:
            facts = self.facts(name)
            if facts is None:
                if self.bucket.head(f"{self.current}/{name}", False) is None:
                    done.add(name)
                else:
                    self.failed.append(f"{self.device}/{name}: its name does not say what it shows")
                continue
            picture = self.take(name, facts)
            if picture is None:
                done.add(name)  # gone already, or written over by another commit: not the candidate's
            elif self.placed(folder, name, picture, main):
                done.add(name)
            else:
                pictures[name] = picture
        if not pictures:
            return done, 0
        outcome = folder.publish(pictures)
        after = folder.read()[0]
        for name, picture in pictures.items():
            if self.placed(folder, name, picture, after):
                done.add(name)
            else:
                self.failed.append(f"{self.device}/{name}: {outcome.failed.get(name, 'not in its place')}")
        return done, len(outcome.uploaded)

    def delete(self, key: str) -> None:
        if not (self.job["issue"] and key.startswith(f"screenshots/{self.job['project']}/issues/{self.job['issue']}/")):
            raise upload.UploadError("refused to delete outside the folder of the issue")
        if self.bucket.delete(key) != "written":
            raise upload.UploadError(f"DELETE {key}: no answer")

    def remove(self, name: str) -> bool:
        """The picture and its copy before, unless another job has drawn it since it was read."""
        key = f"{self.current}/{name}"
        head = self.bucket.head(key, False)
        now = self.folder.read()[0]  # after the HEAD: a job claims before it writes
        if any(now[part].get(name) != self.index[part].get(name) for part in ("pictures", "claims")):
            return False
        if (self.bucket.head(key, False) or {}).get("etag") != (head or {}).get("etag"):
            return False
        self.delete(key)
        self.delete(f"{self.previous}/{name}")
        return True

    def forget(self, gone: set) -> None:
        """Take what is gone out of the index, and the index itself when nothing is left: last."""
        def mutate(index):
            for part in ("pictures", "claims"):
                for name in gone:
                    if index[part].get(name) == self.index[part].get(name):
                        index[part].pop(name, None)

        left = {*self.index["pictures"], *self.index["claims"]} - gone
        if left:
            self.folder.change(mutate)
        now, etag = self.folder.read()[:2]
        mutate(now)
        if etag and not now["pictures"] and not now["claims"]:
            self.delete(f"{self.current}/index.json")

    def finalize(self) -> tuple[int, int]:
        """(placed, removed)."""
        names = sorted(n for n in {*self.index["pictures"], *self.index["claims"]} if upload.safe_picture(n))
        wanted = [n for n in names if self.candidate(n)]
        ready, placed = self.place(wanted) if wanted else (set(), 0)
        gone = set()
        for name in names:
            if name in wanted and name not in ready or self.drawn_later(name, self.index):
                continue
            if self.remove(name):
                gone.add(name)
        self.forget(gone)
        return placed, len(gone)


def read_job(job: dict) -> dict:
    project, issue = upload.project_name(job["project"], ""), upload.issue_key(job["issue"], "")
    if not issue or not job.get("closed_at") or bool(job.get("commit")) != bool(job.get("committed_at")):
        raise upload.UploadError("the job names no issue, no time of its end, or half a merge")
    return {"project": project, "issue": issue, "closed_at": job["closed_at"], "head": job.get("head") or "",
            "commit": job.get("commit") or "", "committed_at": job.get("committed_at") or ""}


def work(job: dict, environ) -> dict:
    job, bucket = read_job(job), upload.Bucket(environ)
    out = {"placed": 0, "removed": 0, "failed": [], "report": None}
    for device in upload.DEVICES:
        try:
            issue = Issue(bucket, job, device)
            if issue.etag is None:
                continue
            placed, removed = issue.finalize()
            out["placed"] += placed
            out["removed"] += removed
            out["failed"] += issue.failed
        except upload.UploadError as error:
            out["failed"].append(f"{device}: {error}")
    state = State.from_env(environ)
    counted = state and upload.stock(bucket, job["project"])
    if counted:
        try:
            state.report({"pictures": [], "stock": counted})
        except StateError as error:
            out["report"] = str(error)
    return out


def main(argv: list, environ=os.environ) -> int:
    try:
        job = json.loads(sys.stdin.read() if argv[0] == "-" else Path(argv[0]).read_text(encoding="utf-8"))
        out = work(job, environ)
    except upload.UploadError as error:
        print(f"screenshots finalize failed: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(f"screenshots finalize failed: the job cannot be read ({type(error).__name__})", file=sys.stderr)
        return 1
    for failure in out["failed"]:
        print(f"screenshots finalize failed: {failure}", file=sys.stderr)
    print(json.dumps(out))
    return 1 if out["failed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
