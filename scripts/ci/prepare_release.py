#!/usr/bin/env python3
"""Prepare one reserved release: run the project's `.ci/set-version.sh`, then commit what it changed and tag.

The project's script decides which files carry the version, as it does for the project's other CI scripts. `version`
runs it in the checkout before any write token exists and saves the change as a patch. `publish` applies that patch to a
fresh clone, makes one commit if there is one, and pushes the branch and the new tag together. Logs of this
repository are public: nothing read from the target repository is printed.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import traceback
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changelog_notes  # noqa: E402  (the shared changelog promotion, docs/ci-conventions/changelog.md)


class PreparationError(Exception):
    pass


SEMVER = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
                    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")
PROTECTED = {".git", ".github", ".ci"}  # first path components the script may not touch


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


def version_patch(source: Path, reservation: Reservation) -> bytes:
    """Run the project's script in the clean checkout and return what it changed as a patch."""
    source = source.resolve()  # the script runs with this as its working directory, so a relative path would not resolve
    git = Git(source, "")
    require(git.run("rev-parse", "HEAD").decode().strip() == reservation.source, "checkout SHA is not authorized")
    require(not git.run("status", "--porcelain", "--untracked-files=all"), "source checkout must be clean")
    script = source / ".ci/set-version.sh"
    require(script.is_file() and not script.is_symlink() and os.access(script, os.X_OK),
            "an executable .ci/set-version.sh is required")
    # A clean environment: no GITHUB_ENV, GITHUB_PATH or GITHUB_OUTPUT to write to, and no token.
    with tempfile.TemporaryDirectory() as home:
        done = subprocess.run([str(script), "--version", reservation.version, "--build-number", str(reservation.build)],
                              cwd=source, env={"PATH": os.environ.get("PATH", os.defpath), "HOME": home, "LANG": "C.UTF-8"},
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    require(done.returncode == 0, ".ci/set-version.sh failed")
    require(git.run("rev-parse", "HEAD").decode().strip() == reservation.source, "version script moved HEAD")
    changelog = source / "CHANGELOG.md"
    if changelog.exists() or changelog.is_symlink():
        # A project that keeps a CHANGELOG.md gets its Unreleased entries moved under this release; no entries, no release.
        require(changelog.is_file() and not changelog.is_symlink(), "CHANGELOG.md must be a regular file")
        try:
            changelog_notes.promote(changelog, reservation.version, str(reservation.build) if reservation.build else "")
        except changelog_notes.ChangelogError as error:
            # Fixed text: nothing read from the target repository is printed. `changelog_notes.py check` shows the cause locally.
            raise PreparationError("CHANGELOG.md has no valid Unreleased entries for this release "
                                   "(a release with nothing a user would notice does not ship)") from None
    return staged_patch(git)


def staged_patch(git: Git) -> bytes:
    """The staged change as a patch, refused when it deletes, changes a mode or touches a protected path or a link."""
    git.run("add", "--all")
    raw = git.run("diff", "--cached", "--raw", "-z", "--no-renames").decode().split("\0")
    for info, path in zip(raw[0::2], raw[1::2]):
        old_mode, new_mode, _, _, status = info[1:].split()
        require(status in ("A", "M") and new_mode in ("100644", "100755") and (status == "A" or old_mode == new_mode),
                "the version script may only add or edit regular files")
        require(path.split("/")[0] not in PROTECTED, "the version script may not touch .git, .github or .ci")
    return git.run("diff", "--cached", "--binary", "--full-index", "--no-renames")


def tagged_result(git: Git, reservation: Reservation, tag: str, tag_sha: str, tree: str, changed: bool) -> str:
    git.run("fetch", "--depth=1", "--no-tags", "origin", f"refs/tags/{tag}", remote=True)
    commit = git.run("rev-parse", "FETCH_HEAD^{commit}").decode().strip()
    require(commit == tag_sha, "tag changed while being fetched")
    if commit == reservation.source:
        require(not changed, "existing tag's source does not match what the version script makes")
        return commit
    require(reservation.source == reservation.tip and changed, "tag is not at the authorized source")
    header, message = git.run("cat-file", "commit", commit).split(b"\n\n", 1)
    parents = [line[7:].decode() for line in header.splitlines() if line.startswith(b"parent ")]
    require(parents == [reservation.source] and message == commit_message(reservation, tag)
            and git.run("rev-parse", f"{commit}^{{tree}}").decode().strip() == tree,
            "existing tag does not select this reservation's version commit")
    return commit


def commit_message(reservation: Reservation, tag: str) -> bytes:
    return f"Prepare release {tag}\n\nRelease-Preparation: {reservation.id}\n".encode()


def publish(source: Path, repository: str, tag: str, reservation: Reservation, patch: bytes, token: str,
            *, expected_origin=None) -> str:
    """Commit the patch if there is one and push branch and tag together; return the tagged commit."""
    source = source.resolve()
    git = Git(source, token)
    origin = expected_origin or f"https://github.com/{repository}"
    for args in (("remote", "get-url", "--all", "origin"), ("remote", "get-url", "--push", "--all", "origin")):
        require(git.run(*args).decode().splitlines() in ([origin], [origin + ".git"]),
                "checkout origin does not match the authorized repository")
    require(git.run("rev-parse", "HEAD").decode().strip() == reservation.source, "checkout SHA is not authorized")
    if patch:
        git.run("apply", "--index", "--binary", data=patch)
        staged_patch(git)
    tree = git.run("write-tree").decode().strip()
    branch_ref, tag_ref = f"refs/heads/{reservation.branch}", f"refs/tags/{tag}"
    refs = git.refs(branch_ref, tag_ref)
    require(branch_ref in refs, "reserved branch does not exist")
    if tag_ref not in refs:
        require(not reservation.existing, "reserved existing tag disappeared")
        require(refs[branch_ref] == reservation.tip, "reserved branch tip changed")
        require(not patch or reservation.source == reservation.tip,
                "historical source needs version changes; owner decision required")
        result = reservation.source
        if patch:
            result = git.run("commit-tree", tree, "-p", reservation.source, data=commit_message(reservation, tag)).decode().strip()
        # The reservation marker is how ci-broker recognizes the tag of this release.
        metadata = json.dumps({"commit": result, "id": reservation.id, "repository": repository.lower(), "tag": tag},
                              separators=(",", ":"))
        tagger = git.run("var", "GIT_COMMITTER_IDENT").decode().strip()
        tag_object = git.run("mktag", data=(f"object {result}\ntype commit\ntag {tag}\ntagger {tagger}\n\n"
                                             f"Release {tag}\n\nagent-state-release: {metadata}\n").encode()).decode().strip()
        push = [f"{tag_object}:{tag_ref}"] + ([f"{result}:{branch_ref}"] if patch else [])
        succeeded = git.push(push, branch_ref, reservation.tip, tag_ref)
        # Read back in either case: the acknowledgement of a successful push may have been lost.
        refs = git.refs(branch_ref, tag_ref)
        require(tag_ref in refs, "atomic release push failed" if not succeeded else "pushed tag is missing")
    return tagged_result(git, reservation, tag, refs.get(tag_ref + "^{}", refs[tag_ref]), tree, bool(patch))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("validate", "version", "publish"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--patch", type=Path)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--preparation", required=True)
    args = parser.parse_args()
    try:
        reservation = Reservation.parse(args.preparation, args.repository, args.tag)
        if args.phase == "validate":
            return
        require(args.source is not None and args.patch is not None, "source and patch are required")
        if args.phase == "version":
            require(not os.environ.get("RELEASE_PUSH_TOKEN"), "the version script must run without the write token")
            args.patch.write_bytes(version_patch(args.source, reservation))
            return
        token = os.environ.get("RELEASE_PUSH_TOKEN", "")
        require(token, "RELEASE_PUSH_TOKEN is required")
        print(publish(args.source, args.repository, args.tag, reservation, args.patch.read_bytes(), token))
    except Exception as error:  # noqa: BLE001 - a traceback could quote private source
        # Fixed names only: the phase, the function of this file and the exception class, never a message or a path.
        frames = [f.name for f in traceback.extract_tb(error.__traceback__) if Path(f.filename).name == Path(__file__).name]
        parser.exit(1, f"release preparation: {error}\n" if isinstance(error, PreparationError)
                    else f"release preparation: {args.phase} failed in {frames[-1] if frames else 'main'} "
                         f"({type(error).__name__})\n")


if __name__ == "__main__":
    main()
