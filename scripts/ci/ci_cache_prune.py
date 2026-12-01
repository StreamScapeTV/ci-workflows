"""Prune superseded CI cache entries after a target-branch save (ci-workflows #1235).

Owner decision 705: the stable caches (Gradle dependencies, Android SDK) must never be evicted by per-commit
writes. GitHub evicts the least recently used entries once a repository passes 10 GB, so after a successful
target-branch run of repository.yml this script keeps one entry per cache kind, source repository and target
branch: the entry just saved (and any entry saved after it by a concurrent run). It deletes:

- each older entry of the same kind, repository and target branch (same key prefix, same key shape), and
- the repository's pre-#1219 full Gradle entries (repository-gradle-v3-<os>-<arch>-<repo>-develop-<fp>-<sha>),
  which no restore key matches any more.

It never deletes an entry of another repository, kind or target branch, never the key just saved, never an
entry of another cache ref, and nothing of a kind whose saved key it cannot find on that ref. The native Apple
binary artifacts (apple-binary-artifacts-v1-...) are never pruned: their key names no target branch and the
release workflow apple.yml saves the same kind, so a target-branch prune could delete the release's entry.
Input (environment): GITHUB_TOKEN, CACHE_REPOSITORY (<owner>/<name> that owns the caches), CACHE_REF (the
cache ref, refs/heads/main), SOURCE_REPOSITORY, TARGET_BRANCH, SAVED_KEYS (space-separated keys).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
import re
import sys
from typing import Callable, Iterable
import urllib.error
import urllib.parse
import urllib.request

HEX32 = "[0-9a-f]{32}"
HEX40 = "[0-9a-f]{40}"
PART = "[A-Za-z0-9_]+"  # runner OS, architecture or machine: one dash-free token
OLD_GRADLE_TAIL = f"{HEX32}-{HEX40}"
PER_PAGE = 100

Api = Callable[[str, str], object]


@dataclass(frozen=True)
class Kind:
    name: str
    prefix_pattern: str  # regular expression of the key prefix; group 'platform' is the OS/arch part
    tail: str  # regular expression of what follows the prefix


@dataclass(frozen=True)
class Match:
    kind: Kind
    prefix: str
    platform: str


def slug(value: str) -> str:
    return value.replace("/", "-")


def kinds(source_repository: str, target_branch: str) -> list[Kind]:
    repository = re.escape(slug(source_repository))
    target = re.escape(slug(target_branch))
    platform = f"(?P<platform>{PART}-{PART})"  # runner OS and architecture
    return [
        Kind("gradle-deps", f"repository-gradle-v3-{platform}-{repository}-{target}-deps-", HEX32),
        Kind("gradle-outputs", f"repository-gradle-v3-{platform}-{repository}-{target}-outputs-", f"{HEX32}-{HEX40}"),
        Kind("android-sdk", f"repository-android-sdk-v1-{platform}-{repository}-{target}-", HEX32),
        Kind("apple-compilation", f"apple-compilation-v1-{platform}-{repository}-{target}-", HEX40),
    ]


def classify(key: str, source_repository: str, target_branch: str) -> Match | None:
    for kind in kinds(source_repository, target_branch):
        found = re.fullmatch(f"({kind.prefix_pattern})({kind.tail})", key)
        if found:
            return Match(kind, found.group(1), found.group("platform"))
    return None


def created(entry: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(entry.get("created_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def same_kind(key: str, prefix: str, tail: str) -> bool:
    return key.startswith(prefix) and re.fullmatch(tail, key[len(prefix):]) is not None


def old_gradle_prefix(match: Match, source_repository: str) -> str | None:
    if not match.kind.name.startswith("gradle-"):
        return None
    return f"repository-gradle-v3-{match.platform}-{slug(source_repository)}-develop-"


def list_caches(api: Api, repository: str, prefix: str, ref: str) -> list[dict]:
    entries: list[dict] = []
    page = 1
    while True:
        query = urllib.parse.urlencode({"key": prefix, "ref": ref, "per_page": PER_PAGE, "page": page})
        body = api("GET", f"/repos/{repository}/actions/caches?{query}")
        batch = list(body.get("actions_caches") or [])
        entries.extend(batch)
        total = int(body.get("total_count") or 0)
        if len(batch) < PER_PAGE or len(entries) >= total:
            return entries
        page += 1


def usage(api: Api, repository: str) -> str:
    body = api("GET", f"/repos/{repository}/actions/cache/usage")
    return (f"{body.get('active_caches_count')} entries, {body.get('active_caches_size_in_bytes')} bytes")


def plan(api: Api, repository: str, ref: str, source_repository: str, target_branch: str,
         saved_keys: Iterable[str]) -> list[dict]:
    """Return the entries to delete. Pure apart from the read-only list calls."""
    doomed: dict[int, dict] = {}
    saved = [key for key in saved_keys if key]
    for key in saved:
        match = classify(key, source_repository, target_branch)
        if match is None:
            print(f"::warning::cache prune: {key} is not a known cache kind of {source_repository} "
                  f"{target_branch}; nothing pruned for it")
            continue
        siblings = [entry for entry in list_caches(api, repository, match.prefix, ref)
                    if entry.get("ref") == ref and same_kind(str(entry.get("key", "")), match.prefix, match.kind.tail)]
        current = [entry for entry in siblings if entry.get("key") == key]
        if not current:
            print(f"::warning::cache prune: saved key {key} is not listed on {ref}; nothing pruned for "
                  f"{match.kind.name}")
            continue
        stamps = [created(entry) for entry in current]
        if any(stamp is None for stamp in stamps):
            print(f"::warning::cache prune: saved key {key} has no creation time; nothing pruned for "
                  f"{match.kind.name}")
            continue
        saved_at = max(stamps)
        for entry in siblings:
            if entry.get("key") in saved:
                continue
            stamp = created(entry)
            if stamp is not None and stamp < saved_at:
                doomed[int(entry["id"])] = entry
            else:
                print(f"cache prune: kept {entry.get('key')} ({match.kind.name}, saved after {key})")
        old_prefix = old_gradle_prefix(match, source_repository)
        if old_prefix:
            for entry in list_caches(api, repository, old_prefix, ref):
                entry_key = str(entry.get("key", ""))
                if entry.get("ref") == ref and same_kind(entry_key, old_prefix, OLD_GRADLE_TAIL) \
                        and entry_key not in saved:
                    doomed[int(entry["id"])] = entry
    return sorted(doomed.values(), key=lambda entry: str(entry.get("key")))


def prune(api: Api, repository: str, ref: str, source_repository: str, target_branch: str,
          saved_keys: Iterable[str]) -> int:
    saved = [key for key in saved_keys if key]
    print(f"cache prune: {repository} {ref}, source {source_repository} target {target_branch}")
    for key in saved:
        print(f"cache prune: saved {key}")
    print(f"cache prune: usage before: {usage(api, repository)}")
    entries = plan(api, repository, ref, source_repository, target_branch, saved)
    freed = 0
    for entry in entries:
        api("DELETE", f"/repos/{repository}/actions/caches/{int(entry['id'])}")
        size = int(entry.get("size_in_bytes") or 0)
        freed += size
        print(f"cache prune: deleted {entry.get('key')} ({size} bytes, created {entry.get('created_at')})")
    print(f"cache prune: deleted {len(entries)} entr{'y' if len(entries) == 1 else 'ies'}, {freed} bytes")
    print(f"cache prune: usage after: {usage(api, repository)}")
    return len(entries)


def github_api(token: str, base: str) -> Api:
    def call(method: str, path: str) -> object:
        request = urllib.request.Request(
            base.rstrip("/") + path, method=method,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "ci-workflows-cache-prune"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
        return json.loads(data) if data else {}
    return call


def main() -> int:
    environ = os.environ
    names = ("GITHUB_TOKEN", "CACHE_REPOSITORY", "CACHE_REF", "SOURCE_REPOSITORY", "TARGET_BRANCH")
    missing = [name for name in names if not environ.get(name)]
    if missing:
        print(f"::warning::cache prune skipped: missing {', '.join(missing)}")
        return 1
    saved = environ.get("SAVED_KEYS", "").split()
    if not saved:
        print("cache prune: no cache saved; nothing to prune")
        return 0
    api = github_api(environ["GITHUB_TOKEN"], environ.get("GITHUB_API_URL") or "https://api.github.com")
    try:
        prune(api, environ["CACHE_REPOSITORY"], environ["CACHE_REF"], environ["SOURCE_REPOSITORY"],
              environ["TARGET_BRANCH"], saved)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
        print(f"::warning::cache prune failed: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
