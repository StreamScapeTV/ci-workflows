"""Publishing into one folder while other jobs publish into it too (Agent State NS-55.14). No lock, no conditional
delete or copy.

``index.json`` holds ``pictures`` (name to entry) and ``claims`` (name to the commit of a job that is about to write or
remove that picture). It is written only if it is still what was read. A job claims what no later commit has an entry or
a claim for; for each picture it reads the object's ETag, then the index once more, and writes only if both still hold;
at the end it merges its entries into the index of then and takes its claims out. For each picture the later commit wins.

An entry's ``previous`` names what lies in the folder before: the checksum, commit and time of the entry that was there.
It is there only when that is known: a claim takes it out before anything is copied over the object it names, and
keeps it in the claim.

A picture with the bytes that lie there already is neither copied nor uploaded; only its entry is written anew.
A job publishes ``AT_ONCE`` pictures at a time; what it says of them is in the order of their names.

An entry's ``source`` says who took the picture, ``ci`` or ``walk``. A walker's picture without ``__walk`` in its name is
that of a passed step: when it took its place, the ``__walk`` ones of its step, state, action and appearance are removed.

A job that dies leaves an index that can be read, and its claims. A claim only ever names a commit, so it stops nothing
but earlier commits: the next job of that commit or a later one takes it over, and its entry repairs the picture.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import random
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from screenshots_bucket import SHA_HEADER, UploadError

INDEX_TRIES, PICTURE_TRIES = 40, 8
AT_ONCE = 8  # pictures of one job that are on their way at the same time


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def source_of(name: str, record: dict | None) -> str:
    """Who took the picture of an entry or claim; one that does not say is read from the name."""
    return (record or {}).get("source") or ("walk" if name.endswith("__walk.png") else "ci")


@dataclass
class Picture:
    body: bytes
    facts: dict  # route, state, step, action, appearance
    source: str = "ci"

    def __post_init__(self) -> None:
        self.sha256 = hashlib.sha256(self.body).hexdigest()

    def holds(self, head: dict) -> bool:
        """Whether the object of this HEAD reply has these bytes."""
        return head.get(SHA_HEADER) == self.sha256 or head.get("etag") == f'"{hashlib.md5(self.body).hexdigest()}"'


@dataclass
class Outcome:
    uploaded: list = field(default_factory=list)
    later: list = field(default_factory=list)  # left out: a later commit has the picture
    failed: dict = field(default_factory=dict)  # name to why
    lost: list = field(default_factory=list)  # removed while another job was writing it: it is missing again


class Folder:
    """One job's publishing into one device folder."""

    def __init__(self, bucket, current: str, previous: str, head: dict, commit: str, committed_at: str) -> None:
        self.bucket, self.current, self.previous, self.head = bucket, current, previous, head
        self.commit, self.committed_at, self.token = commit, committed_at, uuid.uuid4().hex
        self.copied: set = set()  # names whose object in the folder before this job wrote over
        self.before: dict = {}  # name to what this job knows of the object it kept there
        self.unchanged: set = set()  # names whose bytes lay there already

    def later(self, record) -> bool:
        """An entry or claim of a later commit. One without a commit time (an old entry) is never later."""
        return isinstance(record, dict) and str(record.get("committed_at") or "") > self.committed_at

    def mine(self, claim) -> bool:
        return isinstance(claim, dict) and claim.get("by") == self.token

    def read(self) -> tuple[dict, str | None, UploadError | None]:
        """The index, its ETag, and the refusal when it could not be read for one."""
        key, refused = f"{self.current}/index.json", None
        try:
            reply = self.bucket.request("GET", key, missing_ok=True)
        except UploadError as error:
            if not error.denied:
                raise
            # Not there yet, or a key that is refused: writing "only if there is none" tells which.
            reply, refused = None, error
        if reply is None:
            return {"pictures": {}, "claims": {}}, None, refused
        try:
            document = json.loads(reply[1])
            index = {"pictures": dict(document["pictures"]), "claims": dict(document.get("claims") or {})}
        except (ValueError, KeyError, TypeError):
            raise UploadError(f"{key} cannot be read; nothing of it is changed") from None
        return index, reply[0].get("etag"), None

    def change(self, mutate) -> None:
        """``mutate(index)`` on the index of now, until one write of it is taken. After a lost answer the index is read
        again and ``mutate`` run again, so it must give the same when it was written already."""
        key = f"{self.current}/index.json"
        for attempt in range(INDEX_TRIES):
            index, etag, refused = self.read()
            mutate(index)
            document = {**self.head, "pictures": dict(sorted(index["pictures"].items()))}
            if index["claims"]:
                document["claims"] = dict(sorted(index["claims"].items()))
            result = self.bucket.write(key, json.dumps(document, indent=1).encode(), "application/json", etag)
            if result == "written":
                return
            if refused and result == "changed":
                raise refused
            time.sleep(random.uniform(0, min(attempt * 0.05, 1.0)))
        raise UploadError(f"{key} keeps changing; not written")

    def superseded(self, index: dict, pictures: dict) -> dict:
        """The ``__walk`` pictures that a passed one of ``pictures`` supersedes: their name to its name."""
        same, found = ("step", "state", "action", "appearance"), {}
        for name, picture in pictures.items():
            if (picture.source != "walk" or name.endswith("__walk.png") or picture.facts.get("step") is None
                    or self.later(index["pictures"].get(name)) or self.later(index["claims"].get(name))):
                continue
            for other, entry in index["pictures"].items():
                if (other.endswith("__walk.png") and other not in pictures
                        and all(entry.get(f) == picture.facts.get(f) for f in same)):
                    found[other] = name
        return found

    def claim(self, names: dict, removals) -> tuple[set, set, set]:
        """Claim ``names`` (name to Picture) and what ``removals(index)`` gives. Returns the names claimed, those to remove, and those
        whose claim was that of a removal, which may still delete the object."""
        claimed, removing, contested = set(), set(), set()

        def mutate(index):
            claimed.clear()
            removing.clear()
            for name in [*sorted(names), *removals(index)]:
                before = index["claims"].get(name)
                if self.later(index["pictures"].get(name)) or self.later(before):
                    continue
                claim = {"commit": self.commit, "committed_at": self.committed_at, "by": self.token}
                if name in names:
                    claimed.add(name)
                    if names[name].source == "walk":
                        claim["source"] = "walk"  # for an entry that is made of this claim alone
                    if before and before.get("remove") and not self.mine(before):
                        contested.add(name)
                else:
                    removing.add(name)
                    claim["remove"] = True
                index["claims"][name] = claim
                kept = index["pictures"].get(name, {}).pop("previous", None) or (before or {}).get("previous")
                if kept:
                    claim["previous"] = kept

        self.change(mutate)
        return claimed, removing, contested

    def heads(self, keys: list) -> dict:
        """Key to the HEAD reply of an object the index names, ``AT_ONCE`` at a time."""
        with ThreadPoolExecutor(AT_ONCE) as pool:
            return dict(zip(keys, pool.map(lambda key: self.bucket.head(key, True), keys)))

    def holds(self, index: dict, name: str) -> bool:
        claim = index["claims"].get(name)
        return claim is not None and not self.later(claim) and not self.later(index["pictures"].get(name))

    def write(self, key: str, picture: Picture, etag: str | None) -> str:
        return self.bucket.write(key, picture.body, "image/png", etag, {SHA_HEADER: picture.sha256})

    def upload(self, name: str, picture: Picture) -> bool:
        """The old picture to the folder before, the new one into its place; nothing is written when the bytes are the
        same. False: a later commit has it now."""
        key = f"{self.current}/{name}"
        for _ in range(PICTURE_TRIES):
            known = name in self.read()[0]["pictures"]
            old = self.bucket.head(key, known)
            index = self.read()[0]  # after the HEAD: whoever writes later than this changes the ETag
            if not self.holds(index, name):
                return False
            if old and picture.holds(old):
                self.unchanged.add(name)
                return True
            if old and not self.keep(name, old, index["pictures"].get(name)):
                continue
            result = self.write(key, picture, old.get("etag") if old else None)
            if result == "written":
                return True
            if result == "unknown":
                seen = self.bucket.head(key, known)
                if seen and picture.holds(seen):
                    return True
        raise UploadError(f"PUT {key}: not written after {PICTURE_TRIES} tries")

    def keep(self, name: str, old: dict, entry: dict | None) -> bool:
        """The object of the HEAD reply ``old`` to the folder before; False when it is not that one any more. ``entry``
        says what it is only when both name the same bytes."""
        self.copied.add(name)
        self.before.pop(name, None)
        if not self.bucket.copy(f"{self.current}/{name}", f"{self.previous}/{name}", bool(entry), old.get("etag")):
            return False
        if entry and entry.get("sha256") and entry["sha256"] == old.get(SHA_HEADER):
            self.before[name] = {f: entry[f] for f in ("sha256", "commit", "at") if entry.get(f)}
        return True

    def put_back(self, name: str, picture: Picture, entry: dict) -> None:
        """This job wrote over a later commit whose bytes were the same as before, so that its ETag was too: they are
        in the folder before."""
        sha = self.before.get(name, {}).get("sha256")
        if sha and sha == entry.get("sha256") != picture.sha256:
            head = self.bucket.head(f"{self.current}/{name}", True)
            if head and picture.holds(head):
                self.bucket.copy(f"{self.previous}/{name}", f"{self.current}/{name}", True)

    def still_mine(self, index: dict, name: str) -> bool:
        return self.mine(index["claims"].get(name)) and not self.later(index["pictures"].get(name))

    def remove(self, name: str) -> None:
        """Move a picture that is gone to the folder before, unless another job has claimed it since."""
        key = f"{self.current}/{name}"
        for _ in range(PICTURE_TRIES):
            known = name in self.read()[0]["pictures"]
            old = self.bucket.head(key, known)
            if not old:
                return
            index = self.read()[0]  # after the HEAD, as in upload: a later job's picture is never copied over the one it kept
            if not self.still_mine(index, name):
                return
            if not self.keep(name, old, index["pictures"].get(name)):
                continue
            if not self.still_mine(self.read()[0], name):
                return
            if self.bucket.delete(key) == "written":
                return
        raise UploadError(f"DELETE {key}: not removed after {PICTURE_TRIES} tries")

    def entry(self, picture: Picture) -> dict:
        at = now()  # "at" is what Agent State reads today
        return {"commit": self.commit, "committed_at": self.committed_at, "at": at, "uploaded": at,
                "sha256": picture.sha256, "size": len(picture.body), "device": self.head.get("device"), **picture.facts,
                "source": picture.source}

    def merge(self, written: dict, removed: set, contested: set, outcome: Outcome) -> None:
        entries = {}  # made once, so a second try writes the same

        def mutate(index):
            outcome.lost.clear()
            held = set()  # the entries of this job that say what lies in the folder before
            current = [n for n in written if not self.later(index["pictures"].get(n))]
            previous = [n for n in current if n in self.unchanged - self.copied
                        and self.mine(index["claims"].get(n)) and index["claims"][n].get("previous")]
            replies = self.heads([*(f"{self.current}/{n}" for n in current),
                                  *(f"{self.previous}/{n}" for n in previous)])
            for name, picture in written.items():
                if self.later(index["pictures"].get(name)):
                    self.put_back(name, picture, index["pictures"][name])
                    continue
                key, claim = f"{self.current}/{name}", index["claims"].get(name)
                head = replies[key]
                # Written again: the removal of an earlier job came after the write, the object that was left as it is
                # is gone, or an earlier job wrote over it, since its ETag had not changed.
                if (name in contested | self.unchanged if head is None
                        else name in self.unchanged and not picture.holds(head)):
                    latest = self.read()[0]  # after the HEAD, as in upload: a later job claims before it writes
                    held_by = latest["claims"].get(name)
                    later = self.later(held_by) or self.later(latest["pictures"].get(name))
                    if not later and (head is None or self.mine(held_by)):
                        self.write(key, picture, head and head.get("etag"))
                        self.before.pop(name, None)  # what lies in the folder before is not known
                        head = self.bucket.head(key, True)
                # An entry says what the object holds; another job's bytes get that job's entry.
                if head is not None and picture.holds(head):
                    entry = dict(entries.setdefault(name, self.entry(picture)))
                    # A job that claimed after this one may have written over the folder before.
                    if self.mine(claim):
                        kept = self.before.get(name)
                        if name in self.unchanged and name not in self.copied and claim.get("previous"):
                            seen = replies[f"{self.previous}/{name}"]
                            if seen and seen.get(SHA_HEADER) == claim["previous"]["sha256"]:
                                kept = claim["previous"]
                        if kept:
                            entry["previous"] = kept
                            held.add(name)
                    index["pictures"][name] = entry
            for name in self.copied - held:
                index["pictures"].get(name, {}).pop("previous", None)
            for name in removed:
                claim = index["claims"].get(name)
                if self.mine(claim):
                    if not self.later(index["pictures"].get(name)):
                        index["pictures"].pop(name, None)
                elif claim is None and name in index["pictures"] and self.bucket.head(f"{self.current}/{name}", True) is None:
                    del index["pictures"][name]
                    outcome.lost.append(name)
            for name in [n for n, c in index["claims"].items() if self.mine(c)]:
                del index["claims"][name]

        self.change(mutate)

    def publish(self, pictures: dict, removals=lambda _index: []) -> Outcome:
        """``pictures``: name to Picture. ``removals(index)``: the names that are gone. A picture that fails is named in
        the outcome and the others go on; nothing is removed then."""
        outcome, written, removed, superseded = Outcome(), {}, set(), {}

        def gone(index):
            superseded.clear()
            superseded.update(self.superseded(index, pictures))
            return sorted({*removals(index), *superseded})

        claimed, removing, contested = self.claim(pictures, gone)
        later = set(pictures) - claimed

        def put(name: str) -> str | None:
            try:
                if self.upload(name, pictures[name]):
                    written[name] = pictures[name]
                else:
                    later.add(name)
            except UploadError as error:
                return str(error)
            return None

        try:
            with ThreadPoolExecutor(AT_ONCE) as pool:
                names = sorted(claimed)
                for name, why in zip(names, pool.map(put, names)):
                    if why:
                        outcome.failed[name] = why
            for name in sorted(removing):
                # A superseded one goes when its passed picture is in place; the others only when nothing failed.
                if superseded[name] in written if name in superseded else not outcome.failed:
                    self.remove(name)
                    removed.add(name)
        finally:
            # Also after a broken run, the index says which pictures are new.
            self.merge(written, removed, contested, outcome)
        outcome.uploaded, outcome.later = sorted(written), sorted(later)
        return outcome
