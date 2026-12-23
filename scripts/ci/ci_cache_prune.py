"""Keep the shared CI cache pool of ci-workflows under GitHub's 10 GB limit (ci-workflows #1235, owner 22 Dec 2026).

Every project's CI runs in ci-workflows, so all projects share one 10 GB cache pool; once it is full GitHub evicts
the least recently used entries and caches go cold. Two modes keep one entry per cache family:

``prune`` (default, job prune_cache of repository.yml, after a successful target-branch run that saved a cache)
keeps one entry per cache kind, source repository and target branch: the entry just saved (and any entry saved
after it by a concurrent run). It deletes:

- each older entry of the same kind, repository and target branch (same key prefix, same key shape), and
- the repository's pre-#1219 full Gradle entries (repository-gradle-v3-<os>-<arch>-<repo>-develop-<fp>-<sha>),
  which no restore key matches any more.

The native Apple binary artifacts (apple-binary-artifacts-v1-<sha256(repo)[:16]>-<machine>-<fingerprint>) name no
target branch; they keep one entry per repository and machine (the newest), whichever workflow saved it.

``sweep`` (workflow ci-cache-budget.yml, on a schedule and on dispatch) applies the same rule to the whole pool:
per family, cache ref and group (the key without its content hash, commit or day) it keeps the newest entry and
deletes the older ones. It reports each family's size against its budget (``BUDGETS``, docs/convention-ci.md) and
warns when the pool passes ``POOL_BUDGET``. Tool caches (Alloy, Tailscale, setup-*) and the Flutter SDK are
reported but never deleted; a key that matches no family is reported as unattributed and never deleted.

Neither mode deletes an entry of another repository, kind or target branch, the key just saved, or an entry of
another cache ref. Input (environment): GITHUB_TOKEN, CACHE_REPOSITORY (<owner>/<name> that owns the caches);
prune also CACHE_REF (refs/heads/main), SOURCE_REPOSITORY, TARGET_BRANCH, SAVED_KEYS (space-separated keys);
sweep also DRY_RUN ('true' lists what it would delete).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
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
HEX64 = "[0-9a-f]{64}"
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
        Kind("apple-binary-artifacts", f"apple-binary-artifacts-v1-{repository_hash(source_repository)}-"
             f"(?P<platform>{PART})-", HEX64),
    ]


def repository_hash(source_repository: str) -> str:
    """The repository part of the Apple binary artifact key (scripts/ci/apple_dependency_cache.py)."""
    return hashlib.sha256(source_repository.encode()).hexdigest()[:16]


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


GB = 1000 ** 3
# Size budget per cache family in bytes, as GitHub reports them (compressed). docs/convention-ci.md lists the same
# numbers; together they stay at POOL_BUDGET, 2 GB under GitHub's 10 GB limit.
# The repository.yml families (apple-compilation, gradle-*, android-sdk) only served the retired iptv projects (their
# entries were deleted on 22 Dec 2026); their budget went to the convention caches of ci-workflows #1297.
BUDGETS = {
    "apple-binary-artifacts": int(2.0 * GB),
    "apple-compilation": int(0.25 * GB),
    "gradle-deps": int(0.25 * GB),
    "gradle-outputs": int(0.25 * GB),
    "android-sdk": int(0.25 * GB),
    "ci-gradle": int(0.5 * GB),
    "ci-swiftpm": int(0.5 * GB),
    "ci-dotnet": int(0.5 * GB),
    "flutter-sdk": int(2.0 * GB),
    "flutter-pub": int(0.55 * GB),
    "xcode-compilation": int(0.5 * GB),
    "tools": int(0.45 * GB),
}
POOL_BUDGET = int(8 * GB)


@dataclass(frozen=True)
class Family:
    name: str
    pattern: str  # full-key regular expression; group 'group' is what entries of one family member share
    prunable: bool = True


SLOT_TAIL = r"(?P<slot>-[a-z][a-z0-9]{0,15})??(?P<partial>-partial)?"
FAMILIES = [
    Family("apple-binary-artifacts", rf"(?P<group>apple-binary-artifacts-v1-[0-9a-f]{{16}}-{PART}-){HEX64}"),
    Family("apple-compilation", rf"(?P<group>apple-compilation-v1-{PART}-{PART}-.+-){HEX40}"),
    Family("gradle-deps", rf"(?P<group>repository-gradle-v3-{PART}-{PART}-.+-deps-){HEX32}"),
    Family("gradle-outputs", rf"(?P<group>repository-gradle-v3-{PART}-{PART}-.+-outputs-){HEX32}-{HEX40}"),
    Family("android-sdk", rf"(?P<group>repository-android-sdk-v1-{PART}-{PART}-.+-){HEX32}"),
    # actions/ci-cache (scripts/ci/ci_cache.py): <prefix><fingerprint>-<day>[-<slot>][-partial]; one entry per slot
    Family("ci-gradle", rf"(?P<group>ci-gradle-v3-[A-Za-z0-9]+-[A-Za-z0-9]+-[0-9a-f]{{16}}-)g[A-Za-z0-9.]+-{HEX32}-[0-9]{{8}}"
           + SLOT_TAIL),
    Family("ci-swiftpm", rf"(?P<group>ci-swiftpm-v1-[A-Za-z0-9]+-[A-Za-z0-9]+-[0-9a-f]{{16}}-){HEX32}-[0-9]{{8}}" + SLOT_TAIL),
    Family("ci-dotnet", rf"(?P<group>ci-dotnet-image-v1-[A-Za-z0-9]+-[A-Za-z0-9]+-){HEX32}"),
    Family("ci-dotnet", rf"(?P<group>ci-dotnet-(?:nuget|pnpm)-v1-[A-Za-z0-9]+-[A-Za-z0-9]+-[0-9a-f]{{16}}-){HEX32}"),
    # convention caches (ci-workflows #1297): one pub cache per project and platform, one compilation cache per project
    Family("flutter-pub", rf"(?P<group>ci-flutter-pub-v1-{PART}-{PART}-[0-9a-f]{{16}}-){HEX32}"),
    Family("xcode-compilation",
           rf"(?P<group>ci-xcode-compilation-v1-{PART}-{PART}-[0-9a-f]{{16}}-)x[A-Za-z0-9]+-{HEX32}-[0-9]{{8}}"),
    # never deleted: a Flutter version another repository still pins must stay; tool caches are one per version
    Family("flutter-sdk", r"(?P<group>flutter-sdk-v1-.+)", prunable=False),
    Family("tools", r"(?P<group>(?:loki-alloy-|action-setup-tailscale/|setup-[a-z]+-).+)", prunable=False),
]


@dataclass(frozen=True)
class Member:
    family: Family
    group: tuple  # (cache ref, key group, slot)
    partial: bool


def member(entry: dict) -> Member | None:
    key = str(entry.get("key", ""))
    for family in FAMILIES:
        found = re.fullmatch(family.pattern, key)
        if found:
            fields = found.groupdict()
            return Member(family, (str(entry.get("ref")), fields["group"], fields.get("slot") or ""),
                          bool(fields.get("partial")))
    return None


def list_all(api: Api, repository: str) -> list[dict]:
    entries: list[dict] = []
    page = 1
    while True:
        query = urllib.parse.urlencode({"per_page": PER_PAGE, "page": page})
        body = api("GET", f"/repos/{repository}/actions/caches?{query}")
        batch = list(body.get("actions_caches") or [])
        entries.extend(batch)
        total = int(body.get("total_count") or 0)
        if len(batch) < PER_PAGE or len(entries) >= total:
            return entries
        page += 1


def sweep_plan(entries: list[dict]) -> list[dict]:
    """Superseded entries: per family group keep the newest complete entry, and a `-partial` entry only when it is
    newer than that. An entry without a creation time keeps its whole group."""
    groups: dict[tuple, list[tuple[dict, Member]]] = {}
    for entry in entries:
        found = member(entry)
        if found is not None and found.family.prunable:
            groups.setdefault((found.family.name,) + found.group, []).append((entry, found))
    doomed: list[dict] = []
    for items in groups.values():
        if any(created(entry) is None for entry, _ in items):
            continue
        items.sort(key=lambda item: created(item[0]), reverse=True)
        complete = [entry for entry, found in items if not found.partial]
        partial = [entry for entry, found in items if found.partial]
        keep = complete[:1]
        if partial and (not complete or created(partial[0]) > created(complete[0])):
            keep.append(partial[0])
        newest = max(created(entry) for entry in keep)
        doomed.extend(entry for entry, _ in items
                      if entry not in keep and created(entry) < newest)
    return sorted(doomed, key=lambda entry: str(entry.get("key")))


def budget_report(entries: list[dict]) -> tuple[list[str], list[str]]:
    """(report lines, warnings) of each family's size against its budget and the pool against POOL_BUDGET."""
    sizes: dict[str, int] = {}
    for entry in entries:
        found = member(entry)
        name = found.family.name if found else "unattributed"
        sizes[name] = sizes.get(name, 0) + int(entry.get("size_in_bytes") or 0)
    lines, warnings = [], []
    for name in sorted(set(sizes) | set(BUDGETS)):
        size, budget = sizes.get(name, 0), BUDGETS.get(name)
        lines.append(f"cache budget: {name} {size} bytes" + (f" of {budget}" if budget is not None else ""))
        if budget is not None and size > budget:
            warnings.append(f"cache family {name} uses {size} bytes, over its budget of {budget}")
    total = sum(sizes.values())
    lines.append(f"cache budget: pool {total} bytes of {POOL_BUDGET} (GitHub limit 10 GB)")
    if total > POOL_BUDGET:
        warnings.append(f"the CI cache pool uses {total} bytes, over its budget of {POOL_BUDGET}")
    return lines, warnings


def sweep(api: Api, repository: str, dry_run: bool) -> int:
    print(f"cache sweep: {repository}{' (dry run)' if dry_run else ''}")
    print(f"cache sweep: usage before: {usage(api, repository)}")
    entries = list_all(api, repository)
    for entry in entries:
        if member(entry) is None:
            print(f"cache sweep: kept unattributed {entry.get('key')} ({entry.get('size_in_bytes')} bytes)")
    doomed = sweep_plan(entries)
    freed = 0
    for entry in doomed:
        if not dry_run:
            api("DELETE", f"/repos/{repository}/actions/caches/{int(entry['id'])}")
        size = int(entry.get("size_in_bytes") or 0)
        freed += size
        print(f"cache sweep: {'would delete' if dry_run else 'deleted'} {entry.get('key')} ({size} bytes, "
              f"created {entry.get('created_at')})")
    print(f"cache sweep: {len(doomed)} superseded entr{'y' if len(doomed) == 1 else 'ies'}, {freed} bytes")
    remaining = entries if dry_run else [entry for entry in entries if entry not in doomed]
    lines, warnings = budget_report(remaining)
    for line in lines:
        print(line)
    for warning in warnings:
        print(f"::warning::{warning}")
    if not dry_run:
        print(f"cache sweep: usage after: {usage(api, repository)}")
    return len(doomed)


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


def main(argv: list[str] | None = None) -> int:
    environ = os.environ
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["sweep"]:
        missing = [name for name in ("GITHUB_TOKEN", "CACHE_REPOSITORY") if not environ.get(name)]
        if missing:
            print(f"::error::cache sweep: missing {', '.join(missing)}")
            return 1
        api = github_api(environ["GITHUB_TOKEN"], environ.get("GITHUB_API_URL") or "https://api.github.com")
        try:
            sweep(api, environ["CACHE_REPOSITORY"], environ.get("DRY_RUN", "false") == "true")
        except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
            print(f"::error::cache sweep failed: {error}")
            return 1
        return 0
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
