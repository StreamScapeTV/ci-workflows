#!/usr/bin/env python3
"""Prepare one reserved release, in two jobs of prepare-release.yml that share no filesystem.

`version` runs the project's script in a job without credentials and reports the changed lines of the version files.
`publish` runs in a new job, from a new checkout and a new copy of this file, holds the write token and never runs
project code. It treats the reported lines as untrusted input.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import uuid


class PreparationError(Exception):
    pass


SEMVER = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
                    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")
VERSION_PATHS = ("VERSION", "RELEASE.md", "agent-client/package.json", "website/package.json",
                 "website/package-lock.json", "chart/Chart.yaml", "pubspec.yaml", "app/build.gradle.kts")


def require(condition, message):
    if not condition:
        raise PreparationError(message)


@dataclass(frozen=True)
class Reservation:
    id: str
    branch: str
    source: str
    tip: str
    version: str
    build: int
    existing: bool

    @classmethod
    def parse(cls, raw: str, repository: str, tag: str):
        require(REPOSITORY.fullmatch(repository) and len(repository) <= 200, "invalid repository")
        try:
            reservation = cls(**json.loads(raw))
            canonical_id = str(uuid.UUID(reservation.id))
        except (ValueError, TypeError, AttributeError) as error:
            raise PreparationError("invalid preparation reservation") from error
        require(reservation.id == canonical_id, "invalid reservation ID")
        require(all(isinstance(value, str) and SHA.fullmatch(value)
                    for value in (reservation.source, reservation.tip)), "invalid reservation commits")
        require(isinstance(reservation.branch, str) and 0 < len(reservation.branch) <= 200
                and not reservation.branch.startswith("-"), "invalid reservation branch")
        ref = subprocess.run(["git", "check-ref-format", f"refs/heads/{reservation.branch}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(ref.returncode == 0, "invalid reservation branch")
        require(isinstance(reservation.version, str) and len(reservation.version) <= 64
                and SEMVER.fullmatch(reservation.version), "invalid reserved version")
        require(type(reservation.build) is int and 0 <= reservation.build < 9999999999,
                "invalid reserved build")
        require(type(reservation.existing) is bool, "invalid existing-tag indicator")
        expected = f"{reservation.version}_{reservation.build}" if reservation.build else reservation.version
        require(tag == expected, "tag does not match the reserved version and build")
        return reservation


def git_environment(token: str = "") -> dict:
    env = {"PATH": os.defpath + ":" + os.environ.get("PATH", ""), "LANG": "C.UTF-8",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "Agent State Release", "GIT_AUTHOR_EMAIL": "release@users.noreply.github.com",
           "GIT_COMMITTER_NAME": "Agent State Release", "GIT_COMMITTER_EMAIL": "release@users.noreply.github.com"}
    if token:
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {auth}",
                   GIT_CONFIG_KEY_1="http.followRedirects", GIT_CONFIG_VALUE_1="false")
    return env


class Git:
    def __init__(self, source: Path, token: str):
        self.source = source
        self.token = token

    def run(self, *args, remote=False, data=None, extra_env=None, allow_failure=False) -> bytes:
        env = git_environment(self.token if remote else "")
        env.update(extra_env or {})
        result = subprocess.run(["git", "-C", str(self.source), "-c", "core.hooksPath=" + os.devnull,
                                 "-c", "credential.helper=", *args], env=env, input=data, capture_output=True)
        if result.returncode:
            if allow_failure:
                return b""
            raise PreparationError(f"Git {args[0]} failed")
        return result.stdout

    def refs(self, branch: str, tag: str) -> dict:
        raw = self.run("ls-remote", "origin", branch, tag, tag + "^{}", remote=True)
        return {ref: sha for sha, ref in (line.split("\t") for line in raw.decode().splitlines())}

    def push(self, args: list[str], branch: str, expected_tip: str, tag: str) -> bool:
        # Git's pre-push hook sees the refs advertised by this very push. Check the
        # old branch tip there as well as before preparation, without force-pushing.
        with tempfile.TemporaryDirectory() as directory:
            hook = Path(directory) / "pre-push"
            hook.write_text("#!/bin/sh\n"
                            "while read local_ref local_sha remote_ref remote_sha; do\n"
                            '  if [ "$remote_ref" = "$EXPECTED_BRANCH" ]; then\n'
                            '    [ "$remote_sha" = "$EXPECTED_TIP" ] || exit 1\n'
                            '  elif [ "$remote_ref" = "$EXPECTED_TAG" ]; then\n'
                            '    [ "$remote_sha" = 0000000000000000000000000000000000000000 ] || exit 1\n'
                            '  else exit 1; fi\n'
                            "done\n")
            hook.chmod(0o700)
            result = subprocess.run(["git", "-C", str(self.source), "-c", f"core.hooksPath={directory}",
                                     "-c", "credential.helper=", "push", "--atomic", "origin", *args],
                                    env={**git_environment(self.token), "EXPECTED_BRANCH": branch,
                                         "EXPECTED_TIP": expected_tip, "EXPECTED_TAG": tag}, capture_output=True)
            return result.returncode == 0


def snapshot(root: Path) -> dict:
    """Record files, modes and symlinks without following a repository symlink."""
    result = {}
    def walk(directory):
        for path in directory.iterdir():
            if path == root / ".git":
                continue
            mode = path.lstat().st_mode
            name = path.relative_to(root).as_posix()
            if stat.S_ISDIR(mode):
                result[name] = (mode, None)
                walk(path)
            elif stat.S_ISREG(mode):
                result[name] = (mode, hashlib.sha256(path.read_bytes()).hexdigest())
            elif stat.S_ISLNK(mode):
                result[name] = (mode, os.readlink(path))
            else:
                raise PreparationError("unsupported file in source snapshot")
    walk(root)
    return result


def run_script(directory: Path, reservation: Reservation):
    # Runs on a disposable copy, with none of the step's environment. Output can quote private source and
    # this repository's run logs are public, so it is discarded.
    with tempfile.TemporaryDirectory() as home:
        result = subprocess.run([str(directory / ".ci/set-version.sh"), "--version", reservation.version,
                                 "--build-number", str(reservation.build)], cwd=directory,
                                env={"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "LANG": "C.UTF-8"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=180)
    require(result.returncode == 0, ".ci/set-version.sh failed")


def one_field(text: str, pattern: str, expected: str) -> str:
    matches = list(re.finditer(pattern, text, re.M))
    require(len(matches) == 1, "missing or ambiguous version metadata field")
    return text[:matches[0].start(1)] + expected + text[matches[0].end(1):]


def json_metadata(before: str, after: str, path: str, version: str):
    old, new = json.loads(before), json.loads(after)
    require(isinstance(old, dict) and isinstance(new, dict), "invalid package metadata")
    require(isinstance(old.get("version"), str) and new.get("version") == version,
            "package version does not match reservation")
    old["version"] = version
    if path == "website/package-lock.json":
        old_root, new_root = old["packages"][""], new["packages"][""]
        require(isinstance(old_root.get("version"), str) and new_root.get("version") == version,
                "package lock root version does not match reservation")
        old_root["version"] = version
    require(old == new, "unrelated package metadata changed")
    fields = re.compile(r'("version"\s*:\s*)("(?:[^"\\]|\\.)*")')
    old_matches, new_matches = list(fields.finditer(before)), list(fields.finditer(after))
    require(len(old_matches) == len(new_matches), "package version fields changed shape")
    for first, second in zip(old_matches, new_matches):
        old_value, new_value = first.group(2), second.group(2)
        if old_value != new_value:
            require(json.loads(old_value) != json.loads(new_value) and new_value == json.dumps(version),
                    "package version formatting or unrelated field changed")
    require(fields.sub(r'\1"<version>"', before) == fields.sub(r'\1"<version>"', after),
            "package formatting changed")


def validate_metadata(path: str, before: bytes, after: bytes, reservation: Reservation):
    version, build = reservation.version, str(reservation.build)
    old, new = before.decode(), after.decode()
    if path.endswith(".json"):
        json_metadata(old, new, path, version)
        return
    if path == "VERSION":
        if "MARKETING_VERSION" in old:
            expected = one_field(old, r"^MARKETING_VERSION[ \t]*=[ \t]*([0-9A-Za-z.-]+)[ \t]*\r?$", version)
            expected = one_field(expected, r"^CURRENT_PROJECT_VERSION[ \t]*=[ \t]*([0-9]+)[ \t]*\r?$", build)
            require(reservation.build > 0, "Apple version requires a build reservation")
        else:
            expected = one_field(old, r"\A([0-9A-Za-z.-]+)(?:\r?\n)?\Z", version)
    elif path == "RELEASE.md":
        expected = one_field(old, r"^The current standalone version is `([0-9A-Za-z.-]+)`\.[ \t]*\r?$", version)
    elif path == "chart/Chart.yaml":
        expected = one_field(old, r'^version:[ \t]*[\'\"]?([0-9A-Za-z.-]+)[\'\"]?[ \t]*\r?$', version)
        expected = one_field(expected, r'^appVersion:[ \t]*[\'\"]?([0-9A-Za-z.-]+)[\'\"]?[ \t]*\r?$', version)
    elif path == "pubspec.yaml":
        require(reservation.build > 0, "Flutter version requires a build reservation")
        expected = one_field(old, r"^version:[ \t]*([0-9A-Za-z.+-]+)[ \t]*\r?$", f"{version}+{build}")
    elif path == "app/build.gradle.kts":
        require(reservation.build > 0, "Android version requires a build reservation")
        expected = one_field(old, r'^[ \t]*versionName[ \t]*=[ \t]*"([0-9A-Za-z.-]+)"[ \t]*\r?$', version)
        expected = one_field(expected, r"^[ \t]*versionCode[ \t]*=[ \t]*([0-9]+)[ \t]*\r?$", build)
    else:
        raise PreparationError("unapproved version metadata path")
    require(new == expected, f"{path} has unrelated edits or does not match the reservation")


def version_changes(source: Path, reservation: Reservation, runner=run_script) -> dict:
    script = source / ".ci/set-version.sh"
    require(script.is_file() and not script.is_symlink() and not script.parent.is_symlink()
            and script.stat().st_mode & stat.S_IXUSR, "an executable .ci/set-version.sh is required")
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "source"
        shutil.copytree(source, copy, symlinks=True, ignore=lambda root, names: [".git"] if Path(root) == source else [])
        original = snapshot(copy)
        runner(copy, reservation)
        require(not (copy / ".git").exists() and not (copy / ".git").is_symlink(), "version script wrote Git metadata")
        modified = snapshot(copy)
        require(original.keys() == modified.keys(), "version script added or removed files")
        edits = {}
        metadata = set(VERSION_PATHS) & original.keys()
        require(metadata, "no recognized version metadata")
        for path in original:
            old, new = original[path], modified[path]
            require(old[0] == new[0], "version script changed file modes")
            if path in metadata:
                require(stat.S_ISREG(old[0]), "version metadata must be a regular file")
                before, after = (source / path).read_bytes(), (copy / path).read_bytes()
                validate_metadata(path, before, after, reservation)
                if before != after:
                    edits[path] = after
            else:
                require(old == new, "version script changed unrelated files")
        return edits


def commit_message(reservation: Reservation, tag: str) -> bytes:
    return f"Prepare release {tag}\n\nRelease-Preparation: {reservation.id}\n".encode()


def create_commit(git: Git, reservation: Reservation, tag: str, edits: dict) -> str:
    with tempfile.TemporaryDirectory() as directory:
        env = {"GIT_INDEX_FILE": str(Path(directory) / "index")}
        git.run("read-tree", reservation.source, extra_env=env)
        for path, content in edits.items():
            mode = git.run("ls-tree", reservation.source, "--", path).split()[0].decode()
            blob = git.run("hash-object", "-w", "--stdin", data=content).decode().strip()
            git.run("update-index", "--cacheinfo", f"{mode},{blob},{path}", extra_env=env)
        tree = git.run("write-tree", extra_env=env).decode().strip()
        return git.run("commit-tree", tree, "-p", reservation.source,
                       data=commit_message(reservation, tag)).decode().strip()


def tagged_result(git: Git, reservation: Reservation, tag: str, tag_sha: str, edits: dict) -> str:
    git.run("fetch", "--depth=1", "--no-tags", "origin", f"refs/tags/{tag}", remote=True)
    commit = git.run("rev-parse", "FETCH_HEAD^{commit}").decode().strip()
    require(commit == tag_sha, "tag changed while being fetched")
    if commit == reservation.source:
        require(not edits, "existing tag's metadata does not match the reservation")
        return commit
    require(reservation.source == reservation.tip and bool(edits), "tag is not at the authorized source")
    raw = git.run("cat-file", "commit", commit)
    header, message = raw.split(b"\n\n", 1)
    parents = [line[7:].decode() for line in header.splitlines() if line.startswith(b"parent ")]
    require(parents == [reservation.source] and message == commit_message(reservation, tag),
            "existing tag does not select this reservation's version commit")
    # Explicit tree comparison works even when the fetched commit has a shallow boundary.
    expected_paths = sorted(edits)
    changed = git.run("diff", "--name-only", "-z", reservation.source, commit).decode().split("\0")[:-1]
    require(sorted(changed) == expected_paths, "tagged version commit changed unexpected paths")
    for path, expected in edits.items():
        original_mode = git.run("ls-tree", reservation.source, "--", path).split()[0]
        final_mode = git.run("ls-tree", commit, "--", path).split()[0]
        require(original_mode == final_mode and git.run("show", f"{commit}:{path}") == expected,
                "tagged version commit does not contain the exact reserved edits")
    return commit


def version_edits(source: Path, reservation: Reservation) -> str:
    """Run the project's script and return {path: {line index: new line}} for the version files, as JSON.

    Only validated lines are reported: the value travels through a public repository's job outputs.
    """
    report = {}
    for path, after in version_changes(source.resolve(), reservation).items():
        before = (source / path).read_bytes().decode().splitlines(keepends=True)
        lines = after.decode().splitlines(keepends=True)
        require(len(before) == len(lines), "version script changed the number of lines")
        report[path] = {str(index): new for index, (old, new) in enumerate(zip(before, lines)) if old != new}
    return json.dumps(report, sort_keys=True, separators=(",", ":"))


def reported_edits(git: Git, reservation: Reservation, report: str) -> dict:
    """Apply the untrusted report to the authorized commit's own version files and validate the result."""
    changes = json.loads(report)
    require(isinstance(changes, dict), "invalid version edits")
    tree = git.run("ls-tree", "-z", reservation.source, "--", *VERSION_PATHS).decode()
    tracked = {}
    for entry in filter(None, tree.split("\0")):
        info, path = entry.split("\t", 1)
        require(info.split()[0] in ("100644", "100755"), "version metadata must be a regular file")
        tracked[path] = git.run("cat-file", "blob", info.split()[2])
    require(tracked, "no recognized version metadata")
    require(changes.keys() <= tracked.keys(), "version edits name a file that is not version metadata")
    edits = {}
    for path, before in tracked.items():
        lines = before.decode().splitlines(keepends=True)
        replaced = changes.get(path, {})
        require(isinstance(replaced, dict), "invalid version edits")
        for index, line in replaced.items():
            require(index.isdecimal() and int(index) < len(lines) and isinstance(line, str), "invalid version edits")
            lines[int(index)] = line
        after = "".join(lines).encode()
        validate_metadata(path, before, after, reservation)
        if after != before:
            edits[path] = after
    return edits


def publish(source: Path, repository: str, tag: str, reservation: Reservation, report: str, token: str,
            *, expected_origin=None) -> str:
    """Commit the reported version edits if needed and push branch and tag together; return the tagged commit."""
    source = source.resolve()
    git = Git(source, token)
    origin = expected_origin or f"https://github.com/{repository}"
    for args in (("remote", "get-url", "--all", "origin"), ("remote", "get-url", "--push", "--all", "origin")):
        urls = git.run(*args).decode().splitlines()
        require(urls in ([origin], [origin + ".git"]), "checkout origin does not match the authorized repository")
    require(git.run("rev-parse", "HEAD").decode().strip() == reservation.source, "checkout SHA is not authorized")
    edits = reported_edits(git, reservation, report)
    branch_ref, tag_ref = f"refs/heads/{reservation.branch}", f"refs/tags/{tag}"
    refs = git.refs(branch_ref, tag_ref)
    require(branch_ref in refs, "reserved branch does not exist")
    if tag_ref not in refs:
        require(not reservation.existing, "reserved existing tag disappeared")
        require(refs[branch_ref] == reservation.tip, "reserved branch tip changed")
        require(not edits or reservation.source == reservation.tip,
                "historical source needs version edits; owner decision required")
        result = create_commit(git, reservation, tag, edits) if edits else reservation.source
        # The reservation marker is how ci-broker recognizes the tag of this release.
        metadata = json.dumps({"commit": result, "id": reservation.id, "repository": repository.lower(), "tag": tag},
                              separators=(",", ":"))
        tagger = git.run("var", "GIT_COMMITTER_IDENT").decode().strip()
        tag_object = git.run("mktag", data=(f"object {result}\ntype commit\ntag {tag}\ntagger {tagger}\n\n"
                                             f"Release {tag}\n\nagent-state-release: {metadata}\n").encode()).decode().strip()
        push = [f"{tag_object}:{tag_ref}"]
        if edits:
            push.append(f"{result}:{branch_ref}")
        succeeded = git.push(push, branch_ref, reservation.tip, tag_ref)
        # Read back in either case: the acknowledgement of a successful push may have been lost.
        refs = git.refs(branch_ref, tag_ref)
        require(tag_ref in refs, "atomic release push failed" if not succeeded else "pushed tag is missing")
    return tagged_result(git, reservation, tag, refs.get(tag_ref + "^{}", refs[tag_ref]), edits)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("validate", "version", "publish"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--preparation", required=True)
    args = parser.parse_args()
    try:
        reservation = Reservation.parse(args.preparation, args.repository, args.tag)
        if args.phase == "validate":
            return
        require(args.source is not None, "source is required")
        token = os.environ.get("RELEASE_PUSH_TOKEN", "")
        if args.phase == "version":
            require(not token, "the version script must run without the write token")
            print(version_edits(args.source, reservation))
            return
        require(token, "RELEASE_PUSH_TOKEN is required")
        print(publish(args.source, args.repository, args.tag, reservation, os.environ.get("VERSION_EDITS", ""), token))
    except (PreparationError, ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"release preparation: {error}\n" if isinstance(error, PreparationError)
                    else "release preparation: invalid source, metadata or execution failure\n")


if __name__ == "__main__":
    main()
