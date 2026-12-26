#!/usr/bin/env python3
"""The record of the file a release's build step made (Agent State NS-51.8): CI_OUT/release-artifact.json.

    release_artifact.py wanted                              "yes" when this job's build step makes the release file
    release_artifact.py plan                                for the pipeline: old=true|false and at=build|release
    release_artifact.py record --kind K --path P [--check]  write it: commit, kind, target, version, build, path, sha256
    release_artifact.py verify --kind K [--check]           print the path; exit 10 without a record, 1 when a fact or
                                                            the file differs
    release_artifact.py forget [--check]                    remove it

A release is a job whose CI_OPTIONS_JSON.stages has release. A project with its own release script keeps its own way.
A release check (--check) has a record of its own, so no release ever takes a file of one.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def own_script(stage: str) -> bool:
    """A tracked executable .ci/<stage>.sh (or .py, which a machine runs too) of the checkout."""
    entries = git("ls-files", "-s", "--full-name", "--", f":/.ci/{stage}.sh", f":/.ci/{stage}.py")
    return any(line.startswith("100755 ") for line in entries.splitlines())


def stages() -> list:
    try:
        return list(json.loads(os.environ.get("CI_OPTIONS_JSON") or "{}").get("stages") or [])
    except (ValueError, AttributeError, TypeError):
        return []


def wanted() -> bool:
    return "release" in stages() and not own_script("release")


def plan() -> str:
    """old: the release runs as before this record (the project's own release script, which a release check never runs); at:
    the step that makes the file."""
    at_build = wanted() and "build" in stages() and not own_script("build")
    old = own_script("release") and os.environ.get("RELEASE_CHECK") != "true"
    return f"old={'true' if old else 'false'}\nat={'build' if at_build else 'release'}"


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def digest_of(path: Path) -> str:
    """A file's SHA-256; a folder's over its sorted tree. Of an Xcode archive only Products counts: an upload may write the
    archive's own Info.plist."""
    if path.is_file():
        return file_digest(path)
    root = path / "Products" if path.suffix == ".xcarchive" else path
    if not root.is_dir():
        raise OSError(f"{root} is not there")
    digest = hashlib.sha256()
    for item in sorted(root.rglob("*")):
        if item.is_symlink():
            entry = f"link {os.readlink(item)}"
        elif item.is_file():
            entry = f"file {file_digest(item)}"
        else:
            continue
        digest.update(f"{item.relative_to(root).as_posix()}\0{entry}\n".encode())
    return digest.hexdigest()


def record_file(check: bool) -> Path:
    name = "release-check-artifact.json" if check else "release-artifact.json"
    return Path(os.environ["CI_OUT"]) / name


def facts(kind: str) -> dict:
    return {"commit": git("rev-parse", "HEAD").strip(), "kind": kind,
            "target": os.environ.get("CI_PRODUCT_TARGET", ""), "version": os.environ.get("CI_VERSION", ""),
            "build_number": os.environ.get("CI_BUILD_NUMBER", "")}


def record(kind: str, path: str, check: bool) -> None:
    """Written last and at once, so a build that stopped leaves none."""
    file = Path(path).resolve()
    target = record_file(check)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({**facts(kind), "path": str(file), "sha256": digest_of(file)}) + "\n")
    os.replace(temporary, target)


def verify(kind: str, check: bool) -> int:
    try:
        said = json.loads(record_file(check).read_text())
    except FileNotFoundError:
        return 10
    differs = [name for name, value in facts(kind).items() if said.get(name) != value]
    path = Path(said.get("path") or "")
    if not differs:
        try:
            differs = [] if digest_of(path) == said.get("sha256") else ["sha256"]
        except OSError:
            differs = ["file"]
    if differs:
        print(f"the built file is not the one the build step recorded (differs: {', '.join(differs)})", file=sys.stderr)
        return 1
    print(path)
    return 0


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="release_artifact.py")
    parser.add_argument("action", choices=("wanted", "plan", "record", "verify", "forget"))
    parser.add_argument("--kind", default="")
    parser.add_argument("--path", default="")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "wanted":
        print("yes" if wanted() else "")
    elif args.action == "plan":
        print(plan())
    elif args.action == "record":
        record(args.kind, args.path, args.check)
    elif args.action == "forget":
        record_file(args.check).unlink(missing_ok=True)
    else:
        return verify(args.kind, args.check)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
