#!/usr/bin/env python3
"""The one reusable Apple signing keychain step of ci-workflows.

A signing job needs a private keychain for its imported identity. This module is the only place that creates,
unlocks, fills and deletes it. The keychain lives at a static path under ``RUNNER_TEMP`` and every command gets that
path explicitly (``security ... <path>``, ``codesign --keychain <path>``, ``OTHER_CODE_SIGN_FLAGS=--keychain <path>``,
fastlane match ``keychain_name`` and ``keychain_password``). Repository scripts receive it as ``CI_SIGNING_KEYCHAIN``
(path) and ``CI_SIGNING_KEYCHAIN_PASSWORD``.

Nothing here, and nothing generated from here, may change the user's default keychain: the login keychain of a persistent
Mac stays the default (Bitwarden, docker login and agents keep using it). The one change to the user search list is
``add_to_search_list``: Xcode's automatic signing looks for identities only in that list (``--keychain`` reaches codesign,
not Xcode's lookup), so the keychain is appended after the user's own entries for the job and taken out again before it
is deleted. A repository test fails if any other script or workflow sets the user default keychain or search list.

As a program, ``apple_signing_keychain.py for-xcode`` prepares the current ``HOME`` for an Xcode build: see
``for_xcode``.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import subprocess
import sys
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import log_redact  # noqa: E402

DIRECTORY_NAME = "central-apple-signing-v1"
KEYCHAIN_NAME = "signing.keychain-db"
ENV_PATH = "CI_SIGNING_KEYCHAIN"
ENV_PASSWORD = "CI_SIGNING_KEYCHAIN_PASSWORD"
IDENTITY_TRUST = ("-T", "/usr/bin/codesign", "-T", "/usr/bin/security")
INSTALLER_TRUST = (*IDENTITY_TRUST, "-T", "/usr/bin/productbuild", "-T", "/usr/bin/productsign")
XCODE_IDENTITIES = ("Apple Development", "Apple Distribution")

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
        log_redact.register(self.password)  # before its first use: the job's log hides it (NS-37.12)
        self._run(["security", "create-keychain", "-p", self.password, str(self.path)])
        self.unlock()
        self._run(["security", "set-keychain-settings", "-lut", "21600", str(self.path)])
        return self.password

    def unlock(self) -> None:
        self._run(["security", "unlock-keychain", "-p", self._password(), str(self.path)])

    def import_p12(self, p12: Path, p12_password: str, trust: tuple[str, ...] = IDENTITY_TRUST) -> None:
        """Import an identity into this keychain only."""
        self._run(["security", "import", str(p12), "-k", str(self.path), "-P", p12_password, *trust])

    def allow_apple_tools(self) -> None:
        """Let codesign and Xcode use the imported keys without a prompt."""
        self._run(["security", "set-key-partition-list", "-S", "apple-tool:,apple:", "-s", "-k",
                   self._password(), str(self.path)])

    def add_to_search_list(self) -> None:
        """Append this keychain after the user's own search list entries so Xcode finds the imported identities."""
        current = self._search_list()
        if str(self.path) not in current:
            self._run(["security", "list-keychains", "-d", "user", "-s", *current, str(self.path)])

    def remove_from_search_list(self) -> None:
        """Put the user's search list back without this keychain; the other entries keep their order."""
        current = self._search_list()
        rest = [entry for entry in current if entry != str(self.path)]
        # Never write an empty list: deleting the keychain also drops it from the list.
        if rest != current and rest:
            self._run(["security", "list-keychains", "-d", "user", "-s", *rest])

    def _search_list(self) -> list[str]:
        text = self._run(["security", "list-keychains", "-d", "user"]).decode("utf-8", errors="strict")
        entries = [line.strip().strip('"') for line in text.splitlines() if line.strip().strip('"')]
        if any(not entry.startswith("/") for entry in entries):
            raise RuntimeError("user keychain search list invalid")
        return entries

    def identities(self, *, valid_only: bool = True) -> bytes:
        return self._run(identity_arguments(self.path, valid_only=valid_only))

    def installer_identities(self) -> bytes:
        """Installer certificates sign packages, not code, so the code signing lookup does not list them."""
        return self._run(["security", "find-identity", "-v", "-p", "basic", str(self.path)])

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


def _security(argv: list[str]) -> bytes:
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE).stdout


def for_xcode(keychain: Path, home: Path, command: Command = _security) -> list[str]:
    """Put the job's keychain on the search list of ``home`` and return the identity kinds Xcode would not find.

    A stage script runs under a private HOME, and the search list is a preference of HOME, so the list the signing step
    wrote for the runner's own HOME is not the one read there. What ``security`` lists is not proof of what Xcode finds
    (docs/apple-signing-keychain.md), so a caller must not rely on this to keep Xcode from creating a certificate.
    """
    (home / "Library" / "Preferences").mkdir(parents=True, exist_ok=True)  # without it the list is silently not saved
    SigningKeychain(keychain, command).add_to_search_list()
    # No keychain is named: this is the lookup over the search list, as Xcode does it.
    found = command(["security", "find-identity", "-v", "-p", "codesigning"]).decode("utf-8", errors="replace")
    return [kind for kind in XCODE_IDENTITIES if f'"{kind}: ' not in found]


def main(argv: list[str]) -> int:
    if argv != ["for-xcode"]:
        return 2
    missing = for_xcode(Path(os.environ[ENV_PATH]), Path(os.environ["HOME"]))
    for kind in missing:
        print(f"no {kind} identity is visible to Xcode: not building", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
