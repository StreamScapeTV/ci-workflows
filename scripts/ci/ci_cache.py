#!/usr/bin/env python3
"""Cache identity and save guard for per-purpose CI workflows.

``identity`` derives the actions/cache keys. Design rules (see docs/convention-ci.md, section Caching):

* The key names the repository, OS/arch and the toolchain generation (Gradle version) plus a
  fingerprint of tracked dependency inputs and an month. It never names the commit, branch,
  test selector or workflow run.
* The optional slot (the last stage of the request: lint, test or build) is appended to the exact key,
  so a request that ends at ``build`` restores and saves a cache that holds everything its build needed
  and is never blocked by a same-day cache a shorter request (lint only) saved earlier.
* ``restore-keys`` fall back first to the same fingerprint of an older day, then to any entry of
  the same repository/toolchain. A dependency change therefore starts from the previous cache and
  downloads only the difference, instead of starting cold.
* Only the integration branch may save: ``develop``, or ``main`` for a repository that has no
  ``develop``. Other branches, pull requests and tags only restore, so they cannot plant bytes that
  later runs restore. The 10 GB budget is shared by the whole organization, so keys are narrow
  (one entry per repository, toolchain generation, dependency fingerprint and day).

The ``dotnet-image``, ``dotnet-nuget`` and ``dotnet-pnpm`` kinds (the dotnet kind, #1302) follow stricter rules because they
share the one organization-wide 10 GB budget with every other cache (they may add at most ~1.2 GB together): the key is a
pure content hash (the toolchain Dockerfile; the repository's NuGet/pnpm lock inputs), with no day, slot, commit or
branch, so there is at most one entry per key and a lockfile change on the integration branch adds exactly one new entry.
Only the integration branch saves (and only when the exact key is missing, see actions/ci-cache); every other ref
restores only, the exact key first and then, for the two package caches, a repository prefix. The integration branch itself
restores the exact key only, so an entry never accumulates packages of earlier lockfiles. Each kind has a hard size cap
that ``guard`` enforces before a save.

The convention workflows (ci-kind-stage.yml, ci-kind-release.yml; ci-workflows #1297, owner 23 Dec 2026) add three kinds
with the same trust rules. ``home`` is the cache root directory (the runner's temporary directory):

* ``flutter-sdk``: the pinned Flutter SDK (``flutter_version``), keyed by the version, runner OS and architecture only,
  so every Flutter project on that version shares one entry. A channel (``stable``) moves and gets no cache. The
  saving run saves the SDK right after ``flutter --version``, before any project script ran in it.
* ``flutter-pub``: the pub cache (``PUB_CACHE``), keyed by the repository and its tracked pubspec.lock files. A run that
  does not save falls back to the repository's newest entry, then to any Flutter project's entry, so it downloads only
  the difference; the saving run restores the exact key only (one lockfile's packages per entry).
* ``xcode-compilation``: the Xcode compilation cache (CAS; ``CI_COMPILATION_CACHE_DIR``), keyed by the repository, the
  Xcode build version, the SwiftPM fingerprint and the day. The saving run falls back to the same month only, so the
  content-addressed store starts fresh each month instead of growing without bound.

``guard`` refuses to save a cache directory that contains symlinks, is too large or contains a
configured credential value.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Callable

INTEGRATION_BRANCHES = ("develop", "main")
COMPILATION_CACHE_RELATIVE = "Library/Caches/streamscape-ci-compilation-cache"
MAX_CACHE_BYTES = 4 * 1024 * 1024 * 1024
MAX_CACHE_FILES = 200_000
MAX_SCAN_FILE_BYTES = 8 * 1024 * 1024
MAX_IDENTITY_FILES = 512
MAX_IDENTITY_FILE_BYTES = 1024 * 1024
MAX_IDENTITY_TOTAL_BYTES = 8 * 1024 * 1024
DOTNET_KINDS = ("dotnet-image", "dotnet-nuget", "dotnet-pnpm")
CONVENTION_KINDS = ("flutter-sdk", "flutter-pub", "xcode-compilation")
FLUTTER_SDK_RELATIVE = "streamscape-ci-flutter-sdk"  # the directory the retired repository.yml used too: the same cache entry
# Hard caps (uncompressed) before a save: the Flutter SDK after `flutter --version` is about 0.9 GB (0.31 GB compressed,
# Linux, 3.41.4); a pub cache about 0.4 GB (finance-hub); the old Swift compilation cache about 0.4 GB compressed.
CONVENTION_MAX_BYTES = {"flutter-sdk": 2 * 1024 ** 3, "flutter-pub": 1024 ** 3, "xcode-compilation": 3 * 1024 ** 3}
FLUTTER_VERSION = re.compile(r"[A-Za-z0-9._-]{1,64}")
FLUTTER_RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9]+\.[0-9]+\.pre)?")
# Hard caps on the bytes that are saved (guard walks the directory, so these are uncompressed sizes; actions/cache compresses
# the NuGet and pnpm trees roughly 2-3x, the image is stored as an already compressed zstd file). Together at most ~1.2 GB.
DOTNET_MAX_BYTES = {"dotnet-image": 500 * 1024 * 1024, "dotnet-nuget": 600 * 1024 * 1024, "dotnet-pnpm": 700 * 1024 * 1024}
DOTNET_PROFILE_DOCKERFILE = Path(__file__).resolve().parent / "dotnet-container" / "Dockerfile"
MAX_DOTNET_IDENTITY_BYTES = 64 * 1024 * 1024
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
SLOT = re.compile(r"[a-z][a-z0-9-]{0,15}")


def _tracked(root: Path) -> list:
    raw = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                         stdout=subprocess.PIPE).stdout
    return [item.decode("utf-8") for item in raw.split(b"\0") if item]


def _digest(root: Path, selected: list, seed: bytes) -> str:
    digest = hashlib.sha256(seed + b"\0")
    total = 0
    if len(selected) > MAX_IDENTITY_FILES:
        raise SystemExit("cache identity exceeds the reviewed file bound")
    for relative in selected:
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise SystemExit(f"cache identity input must be one regular tracked file: {relative}")
        data = path.read_bytes()
        total += len(data)
        if len(data) > MAX_IDENTITY_FILE_BYTES or total > MAX_IDENTITY_TOTAL_BYTES:
            raise SystemExit("cache identity exceeds the reviewed size bound")
        digest.update(relative.encode() + b"\0" + data + b"\0")
    return digest.hexdigest()


def gradle_inputs(tracked: list) -> list:
    selected = []
    for relative in tracked:
        name = PurePosixPath(relative).name
        parts = PurePosixPath(relative).parts
        if (relative.startswith("gradle/") or relative.endswith((".gradle", ".gradle.kts"))
                or name in {"gradle.properties", "versions.properties", "gradle.lockfile"}
                or (parts and parts[0] in {"buildSrc", "build-logic"})):
            selected.append(relative)
    return sorted(selected)


def dotnet_fingerprint(root: Path, kind: str):
    """Content hash of a repository's NuGet or pnpm lock inputs, or None when it has none (cache disabled, never an error)."""
    tracked = _tracked(root)
    selected = []
    for relative in tracked:
        name = PurePosixPath(relative).name
        if kind == "dotnet-pnpm":
            if name == "pnpm-lock.yaml":
                selected.append(relative)
        elif name in {"Directory.Packages.props", "packages.lock.json"} or name.lower() in {"nuget.config", "global.json"}:
            selected.append(relative)
    if kind == "dotnet-nuget" and not any(PurePosixPath(r).name in {"Directory.Packages.props", "packages.lock.json"} for r in selected):
        selected += [r for r in tracked if r.endswith((".csproj", ".fsproj", ".vbproj"))]
    if not selected:
        return None
    digest = hashlib.sha256(f"ci-{kind}-v1".encode() + b"\0")
    total = 0
    for relative in sorted(selected):
        path = root / relative
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        total += len(data)
        if total > MAX_DOTNET_IDENTITY_BYTES:
            return None
        digest.update(relative.encode() + b"\0" + data + b"\0")
    return digest.hexdigest()


def gradle_version(root: Path) -> str:
    wrapper = root / "gradle/wrapper/gradle-wrapper.properties"
    if wrapper.is_symlink() or not wrapper.is_file():
        raise SystemExit("Gradle cache requires one tracked Gradle wrapper")
    match = re.search(r"gradle-([0-9][0-9A-Za-z.+-]{0,31}?)-(?:bin|all)\.zip", wrapper.read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit("Gradle wrapper distributionUrl is not a recognised Gradle distribution")
    return match.group(1)


def swiftpm_fingerprint(root: Path):
    """Same inputs as the legacy Apple cache: Package.resolved, Package manifests, Xcode package refs."""
    records = []
    for name in sorted(filter(None, _tracked(root))):
        path = root / name
        if name.endswith(".xcodeproj/project.pbxproj"):
            text = path.read_text()
            for section in ("XCRemoteSwiftPackageReference", "XCLocalSwiftPackageReference"):
                match = re.search(r"/\* Begin " + section + r" section \*/(.*?)/\* End " + section + r" section \*/", text, re.S)
                if match:
                    records.append((name + ":" + section, " ".join(match.group(1).split()).encode()))
        elif path.name in ("Package.resolved", "Package.swift") or (
                path.name.startswith("Package@swift-") and path.suffix == ".swift"):
            records.append((name, path.read_bytes()))
    if not records:
        return None
    digest = hashlib.sha256(b"ci-swiftpm-v1\0")
    for name, data in records:
        digest.update(name.encode() + b"\0" + data + b"\0")
    return digest.hexdigest()


def flutter_version(root: Path) -> str:
    """The Flutter SDK a project pins: ./.flutter-version (a version tag or channel), else the `flutter` field of
    ./.fvmrc, else the stable channel. actions/setup-flutter installs exactly this."""
    pin = root / ".flutter-version"
    fvmrc = root / ".fvmrc"
    version = "stable"
    if pin.is_file() and not pin.is_symlink():
        version = "".join(pin.read_text(encoding="utf-8", errors="replace")[:64].split())
    elif fvmrc.is_file() and not fvmrc.is_symlink():
        try:
            value = json.loads(fvmrc.read_text(encoding="utf-8")[:4096]).get("flutter")
        except (ValueError, AttributeError):
            value = None
        if isinstance(value, str) and value.strip():
            version = value.strip()
    if FLUTTER_VERSION.fullmatch(version) is None:
        raise SystemExit("invalid Flutter version pin")
    return version


def pub_fingerprint(root: Path):
    """Content hash of the repository's tracked pubspec.lock files, or None when it has none."""
    selected = [r for r in _tracked(root) if PurePosixPath(r).name == "pubspec.lock"]
    if not selected:
        return None
    return _digest(root, sorted(selected), b"ci-flutter-pub-v1")


def xcode_build_version():
    """The selected Xcode's build version (for example 17A400), or None when xcodebuild is unavailable."""
    try:
        output = subprocess.run(["xcodebuild", "-version"], check=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^Build version ([A-Za-z0-9]{1,16})$", output, re.M)
    return match.group(1) if match else None


def convention_identity(kind: str, root: Path, repo: str, osname: str, arch: str, home: Path,
                        today: datetime.date, trust: str, xcode_build) -> dict:
    trusted = trust == "trusted"
    if kind == "flutter-sdk":
        version = flutter_version(root)
        if FLUTTER_RELEASE.fullmatch(version) is None:
            return {"enabled": "false"}  # a channel name moves: never a cache key
        fingerprint = version
        key = f"flutter-sdk-v1-{osname}-{arch}-{version}"
        restore_keys = ""  # another version is another SDK
        path = home / FLUTTER_SDK_RELATIVE / version
    elif kind == "flutter-pub":
        full = pub_fingerprint(root)
        if full is None:
            return {"enabled": "false"}
        fingerprint = full[:32]
        shared = f"ci-flutter-pub-v1-{osname}-{arch}-"
        key = f"{shared}{repo}-{fingerprint}"
        restore_keys = "" if trusted else f"{shared}{repo}-\n{shared}"
        path = home / "pub-cache"
    else:
        if xcode_build is None:
            return {"enabled": "false"}
        fingerprint = (swiftpm_fingerprint(root) or hashlib.sha256(b"ci-xcode-compilation-v1\0").hexdigest())[:32]
        prefix = f"ci-xcode-compilation-v1-{osname}-{arch}-{repo}-x{xcode_build}-"
        key = f"{prefix}{fingerprint}-{today.strftime('%Y%m%d')}"
        restore_keys = (f"{prefix}{fingerprint}-{today.strftime('%Y%m')}" if trusted
                        else f"{prefix}{fingerprint}-\n{prefix}")
        path = home / "xcode-compilation-cache"
    return {
        "enabled": "true",
        "trust": trust,
        "save_allowed": "true" if trusted else "false",
        "fingerprint": fingerprint,
        "key": key,
        "restore_keys": restore_keys,
        "exact_prefix": key,
        "max_bytes": str(CONVENTION_MAX_BYTES[kind]),
        "paths": path.as_posix(),
    }


def trust_of(ref: str, is_tag: str, integration_branch: str) -> str:
    # "none" = the integration branch could not be determined: fail closed, restore only.
    if integration_branch == "none":
        return "untrusted"
    if integration_branch not in INTEGRATION_BRANCHES:
        raise SystemExit("integration branch must be develop, main or none")
    return "trusted" if is_tag == "false" and ref == integration_branch else "untrusted"


def identity(kind: str, root: Path, repository: str, ref: str, is_tag: str, runner_os: str,
             runner_arch: str, home: Path, today: datetime.date, integration_branch: str = "develop",
             slot: str = "", profile_dockerfile: Path = DOTNET_PROFILE_DOCKERFILE,
             xcode_build: Callable[[], object] = xcode_build_version) -> dict:
    if REPOSITORY.fullmatch(repository) is None:
        raise SystemExit("cache repository is outside the reviewed bound")
    if is_tag not in ("true", "false"):
        raise SystemExit("cache source kind is invalid")
    if slot and SLOT.fullmatch(slot) is None:
        raise SystemExit("cache slot is outside the reviewed bound")
    period = today.strftime("%Y%m%d")
    repo = hashlib.sha256(repository.encode()).hexdigest()[:16]
    arch = re.sub(r"[^A-Za-z0-9]", "", runner_arch)
    osname = re.sub(r"[^A-Za-z0-9]", "", runner_os)
    if kind in CONVENTION_KINDS:
        return convention_identity(kind, root, repo, osname, arch, home, today,
                                   trust_of(ref, is_tag, integration_branch),
                                   xcode_build() if kind == "xcode-compilation" else None)
    if kind == "gradle":
        version = gradle_version(root)
        fingerprint = _digest(root, gradle_inputs(_tracked(root)), b"ci-gradle-v3")[:32]
        prefix = f"ci-gradle-v3-{osname}-{arch}-{repo}-g{version}-"
        paths = [home / "caches/modules-2", home / "caches/build-cache-1", home / "wrapper/dists"]
    elif kind == "swiftpm":
        full = swiftpm_fingerprint(root)
        if full is None:
            return {"enabled": "false"}
        fingerprint = full[:32]
        prefix = f"ci-swiftpm-v1-{osname}-{arch}-{repo}-"
        base = home / "Library/Caches/org.swift.swiftpm"
        # The Swift compilation cache (content addressed) rides with the package cache: same key, same trust rules.
        paths = [base / "artifacts", base / "repositories", home / COMPILATION_CACHE_RELATIVE]
    elif kind in DOTNET_KINDS:
        trust = trust_of(ref, is_tag, integration_branch)
        if kind == "dotnet-image":
            if profile_dockerfile.is_symlink() or not profile_dockerfile.is_file():
                return {"enabled": "false"}
            fingerprint = hashlib.sha256(b"ci-dotnet-image-v1\0" + profile_dockerfile.read_bytes()).hexdigest()[:32]
            prefix = f"ci-dotnet-image-v1-{osname}-{arch}-"
            paths = [home / "image"]
            restore_keys = ""  # a different Dockerfile is a different toolchain: never a prefix fallback
        else:
            full = dotnet_fingerprint(root, kind)
            if full is None:
                return {"enabled": "false"}
            fingerprint = full[:32]
            name = kind.split("-", 1)[1]
            prefix = f"ci-dotnet-{name}-v1-{osname}-{arch}-{repo}-"
            paths = [home / ("nuget" if kind == "dotnet-nuget" else "pnpm-store")]
            # A branch run starts from the repository's newest entry after a lockfile change; the integration branch run
            # that saves a new entry starts cold so the entry holds exactly the packages of its lockfile.
            restore_keys = "" if trust == "trusted" else prefix
        return {
            "enabled": "true",
            "trust": trust,
            "save_allowed": "true" if trust == "trusted" else "false",
            "fingerprint": fingerprint,
            "key": f"{prefix}{fingerprint}",
            "restore_keys": restore_keys,
            "exact_prefix": f"{prefix}{fingerprint}",
            "max_bytes": str(DOTNET_MAX_BYTES[kind]),
            "paths": "\n".join(str(path) for path in paths),
        }
    else:
        raise SystemExit("unsupported cache kind")
    trust = trust_of(ref, is_tag, integration_branch)
    return {
        "enabled": "true",
        "trust": trust,
        "save_allowed": "true" if trust == "trusted" else "false",
        "fingerprint": fingerprint,
        "key": f"{prefix}{fingerprint}-{period}" + (f"-{slot}" if slot else ""),
        "restore_keys": f"{prefix}{fingerprint}-\n{prefix}",
        "exact_prefix": f"{prefix}{fingerprint}-",
        "paths": "\n".join(str(path) for path in paths),
    }


def guard(paths: list, secrets: list, max_bytes: int = MAX_CACHE_BYTES) -> tuple:
    """Return (ok, reason). Missing paths are ignored; at least one real file must exist."""
    total = 0
    files = 0
    for base in paths:
        if not base.exists() and not base.is_symlink():
            continue
        if base.is_symlink() or not base.is_dir():
            return False, "cache root must be one real directory"
        resolved_base = base.resolve(strict=True)
        for current, dirs, names in os.walk(base):
            for name in [*dirs, *names]:
                path = Path(current) / name
                if path.is_symlink():
                    return False, "cache path contains a symlink"
            for name in names:
                path = Path(current) / name
                files += 1
                size = path.stat().st_size
                total += size
                if files > MAX_CACHE_FILES:
                    return False, "cache exceeds the reviewed file limit"
                if total > max_bytes:
                    return False, "cache exceeds the reviewed size limit"
                if os.path.commonpath((str(path.resolve(strict=True)), str(resolved_base))) != str(resolved_base):
                    return False, "cache path escapes its root"
                if secrets and size <= MAX_SCAN_FILE_BYTES:
                    data = path.read_bytes()
                    if any(secret in data for secret in secrets):
                        return False, "cache contains a configured credential value"
    if files == 0:
        return False, "no cache files were produced"
    return True, f"{files} file(s), {total} bytes"


def _write_output(values: dict) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for name, value in values.items():
            if "\n" in value:
                output.write(f"{name}<<CI_CACHE_EOF\n{value}\nCI_CACHE_EOF\n")
            else:
                output.write(f"{name}={value}\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    ident = sub.add_parser("identity")
    ident.add_argument("--kind", required=True, choices=("gradle", "swiftpm", *DOTNET_KINDS, *CONVENTION_KINDS))
    ident.add_argument("--source", required=True)
    ident.add_argument("--home", required=True, help="GRADLE_USER_HOME for gradle, the user HOME for swiftpm, the cache root for the others")
    version = sub.add_parser("flutter-version", help="print the Flutter SDK version or channel the source pins")
    version.add_argument("--source", required=True)
    check = sub.add_parser("guard")
    check.add_argument("--path", action="append", required=True)
    check.add_argument("--max-bytes", type=int, default=MAX_CACHE_BYTES)
    args = parser.parse_args(argv)
    if args.command == "flutter-version":
        print(flutter_version(Path(args.source)))
        return 0
    if args.command == "identity":
        values = identity(
            args.kind, Path(args.source), os.environ["SOURCE_REPOSITORY"], os.environ["SOURCE_REF"],
            os.environ["SOURCE_IS_TAG"], os.environ["RUNNER_OS"], os.environ["RUNNER_ARCH"],
            Path(args.home), datetime.datetime.now(datetime.timezone.utc).date(),
            os.environ.get("INTEGRATION_BRANCH", "develop"), os.environ.get("CACHE_SLOT", ""),
        )
        _write_output(values)
        return 0
    secrets = [value.encode() for name, value in os.environ.items()
               if name.startswith("CI_SECRET_") and len(value) >= 8]
    ok, reason = guard([Path(item) for item in args.path], secrets, args.max_bytes)
    if not ok:
        print(f"::warning::cache save skipped: {reason}", file=sys.stderr)
    else:
        print(f"cache save prepared: {reason}")
    _write_output({"save_allowed": "true" if ok else "false"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
