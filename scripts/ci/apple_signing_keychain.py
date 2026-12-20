#!/usr/bin/env python3
"""The one reusable Apple signing keychain step of ci-workflows.

A signing job needs a private keychain for its imported identity. This module is the only place that creates,
unlocks, fills and deletes it. The keychain lives at a static path under ``RUNNER_TEMP`` and every command gets that
path explicitly (``security ... <path>``, ``codesign --keychain <path>``, ``OTHER_CODE_SIGN_FLAGS=--keychain <path>``,
fastlane match ``keychain_name`` and ``keychain_password``). Repository scripts receive it as ``CI_SIGNING_KEYCHAIN``
(path) and ``CI_SIGNING_KEYCHAIN_PASSWORD``.

Nothing here, and nothing generated from here, may change the user's default keychain or search list: the login keychain
of a persistent Mac stays as the owner left it (Bitwarden, docker login and agents keep using it). A repository test
fails if any script or workflow in this repository sets the user default keychain or search list.
"""
from __future__ import annotations

from pathlib import Path
import secrets
from typing import Callable

DIRECTORY_NAME = "central-apple-signing-v1"
KEYCHAIN_NAME = "signing.keychain-db"
ENV_PATH = "CI_SIGNING_KEYCHAIN"
ENV_PASSWORD = "CI_SIGNING_KEYCHAIN_PASSWORD"
IDENTITY_TRUST = ("-T", "/usr/bin/codesign", "-T", "/usr/bin/security")

Command = Callable[[list[str]], bytes]


def static_directory(runner_temp: Path) -> Path:
    return runner_temp / DIRECTORY_NAME


def identity_arguments(keychain: Path, *, valid_only: bool = True) -> list[str]:
    """Look up code signing identities in this one keychain (never in the user's search list)."""
    return ["security", "find-identity", *(["-v"] if valid_only else []), "-p", "codesigning", str(keychain)]


class SigningKeychain:
    """One temporary keychain at ``path``; ``command`` runs an argv and returns stdout (raises on failure)."""

    def __init__(self, path: Path, command: Command):
        if not path.is_absolute() or not path.name.endswith(".keychain-db"):
            raise ValueError("signing keychain path invalid")
        self.path = path
        self.password: str | None = None
        self._run = command

    def create(self, password: str | None = None) -> str:
        """Create, unlock and set the timeout; the keychain is NOT added to any list. Returns its password."""
        self.password = password or secrets.token_urlsafe(36)
        self._run(["security", "create-keychain", "-p", self.password, str(self.path)])
        self.unlock()
        self._run(["security", "set-keychain-settings", "-lut", "21600", str(self.path)])
        return self.password

    def unlock(self) -> None:
        self._run(["security", "unlock-keychain", "-p", self._password(), str(self.path)])

    def import_p12(self, p12: Path, p12_password: str) -> None:
        """Import an identity into this keychain only."""
        self._run(["security", "import", str(p12), "-k", str(self.path), "-P", p12_password, *IDENTITY_TRUST])

    def allow_apple_tools(self) -> None:
        """Let codesign and Xcode use the imported keys without a prompt."""
        self._run(["security", "set-key-partition-list", "-S", "apple-tool:,apple:", "-s", "-k",
                   self._password(), str(self.path)])

    def identities(self, *, valid_only: bool = True) -> bytes:
        return self._run(identity_arguments(self.path, valid_only=valid_only))

    def codesign_flags(self) -> list[str]:
        """Pass these to codesign; for xcodebuild use ``OTHER_CODE_SIGN_FLAGS`` (see ``xcodebuild_arguments``)."""
        return ["--keychain", str(self.path)]

    def xcodebuild_arguments(self) -> list[str]:
        return [f"OTHER_CODE_SIGN_FLAGS=--keychain {self.path}"]

    def environment(self) -> dict[str, str]:
        """What a repository script needs; the password is a per-run random value that only unlocks this keychain."""
        return {ENV_PATH: str(self.path), ENV_PASSWORD: self._password()}

    def delete(self) -> None:
        self._run(["security", "delete-keychain", str(self.path)])

    def _password(self) -> str:
        if self.password is None:
            raise RuntimeError("signing keychain is not created")
        return self.password
