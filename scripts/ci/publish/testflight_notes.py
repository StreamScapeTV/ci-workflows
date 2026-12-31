#!/usr/bin/env python3
"""Fill "What to Test" of the TestFlight build that testflight.sh has just uploaded (CW#1339).

The text of each language is `fastlane/metadata/<locale>/release_notes.txt` beside the export options (`ios/`, `macos/`,
or the folder of an xcode project). Without such a file it is the version's section of CHANGELOG.md, in the app's primary
language. App Store Connect takes the text as soon as it lists the build, so this waits for that, writes and reads back.

It never fails a release: whatever goes wrong is one WARNING line and exit 0. The App Store Connect key is used for this
text only. Env: CI_OUT, CI_EXPORT_OPTIONS, CI_ALTOOL_TYPE, APP_STORE_CONNECT_*.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apple_manual_signing as apple  # noqa: E402
import changelog  # noqa: E402

PLATFORMS = {"ios": "IOS", "macos": "MAC_OS", "appletvos": "TV_OS"}
MAX_TEXT = 4000  # App Store Connect's limit
WAIT_SECONDS = 30 * 60
POLL_SECONDS = 30


class NotSet(Exception):
    """The text is not set, and trying again does not help."""


class NotYet(Exception):
    """The text is not set yet; trying again may help."""


def uploaded_build(out: Path) -> tuple[str, str, str]:
    """(bundle id, version, build number) of the archive, else of the ipa."""
    for archive in sorted(out.glob("*.xcarchive/Info.plist")):
        info = plistlib.loads(archive.read_bytes()).get("ApplicationProperties", {})
        break
    else:
        for ipa in sorted(out.glob("dist/*.ipa")):
            with zipfile.ZipFile(ipa) as package:
                name = next(n for n in package.namelist() if n.count("/") == 2 and n.endswith(".app/Info.plist"))
                info = plistlib.loads(package.read(name))
            break
        else:
            raise NotSet("no archive or ipa to read the version from")
    return info["CFBundleIdentifier"], info["CFBundleShortVersionString"], info["CFBundleVersion"]


def texts(folder: Path, root: Path, version: str) -> dict[str, str]:
    """Locale -> text; the key "" stands for the app's primary language."""
    found = {path.parent.name: path.read_text(encoding="utf-8").strip()
             for path in sorted(folder.glob("fastlane/metadata/*/release_notes.txt"))}
    found = {locale: text for locale, text in found.items() if text}
    if not found:
        try:
            found = {"": changelog.notes(root / "CHANGELOG.md", version).strip()}
        except changelog.NoOp as reason:
            raise NotSet(f"no fastlane/metadata/<locale>/release_notes.txt, and changelog: {reason}")
    for locale, text in found.items():
        if len(text) > MAX_TEXT:
            raise NotSet(f"the {locale or 'changelog'} text has {len(text)} characters, App Store Connect takes {MAX_TEXT}")
    return found


def call(method: str, path: str, body: dict | None = None) -> dict:
    with tempfile.TemporaryDirectory() as temporary:  # a token lasts ten minutes, less than the wait
        jwt = apple.token(Path(temporary))
    status, content = apple.request(method, f"{apple.API}/{path}", jwt, None if body is None else json.dumps(body).encode())
    if status in (200, 201):
        return json.loads(content)
    what = f"App Store Connect answered HTTP {status} to {method} {path.split('?')[0].split('/')[0]}"
    raise (NotSet if status in (401, 403) else NotYet)(what)


def set_texts(bundle: str, version: str, number: str, platform: str, wanted: dict[str, str]) -> list[str]:
    app = next((a for a in call("GET", "apps?" + urlencode({"filter[bundleId]": bundle}))["data"]
                if a["attributes"]["bundleId"] == bundle), None)
    if app is None:
        raise NotSet(f"App Store Connect has no app {bundle}")
    builds = call("GET", "builds?" + urlencode({
        "filter[app]": app["id"], "filter[version]": number, "filter[preReleaseVersion.version]": version,
        "filter[preReleaseVersion.platform]": platform, "limit": 1}))["data"]
    if not builds:
        raise NotYet("App Store Connect does not list the build")
    build = builds[0]["id"]
    wanted = {locale or app["attributes"]["primaryLocale"]: text for locale, text in wanted.items()}

    def current() -> dict[str, dict]:
        return {row["attributes"]["locale"]: row for row in call("GET", f"builds/{build}/betaBuildLocalizations")["data"]}

    def missing(rows: dict[str, dict]) -> list[str]:
        return [locale for locale, text in wanted.items()
                if locale not in rows or (rows[locale]["attributes"]["whatsNew"] or "").strip() != text]

    rows = current()
    for locale in missing(rows):
        data = {"type": "betaBuildLocalizations", "attributes": {"whatsNew": wanted[locale]}}
        if locale in rows:
            data["id"] = rows[locale]["id"]
            call("PATCH", f"betaBuildLocalizations/{data['id']}", {"data": data})
        else:
            data["attributes"]["locale"] = locale
            data["relationships"] = {"build": {"data": {"type": "builds", "id": build}}}
            call("POST", "betaBuildLocalizations", {"data": data})
    if left := missing(current()):
        raise NotYet(f"App Store Connect does not show the written text of {', '.join(left)}")
    return sorted(wanted)


def run() -> str:
    bundle, version, number = uploaded_build(Path(os.environ["CI_OUT"]))
    folder = Path(os.environ.get("CI_EXPORT_OPTIONS") or "ExportOptions.plist").parent
    root = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip() or ".")
    wanted = texts(folder, root, version)
    platform = PLATFORMS[os.environ.get("CI_ALTOOL_TYPE") or "ios"]
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            locales = set_texts(bundle, version, number, platform, wanted)
            return f"What to Test of {version} ({number}) is set and read back: {', '.join(locales)}"
        except NotYet as reason:
            if time.monotonic() >= deadline:
                raise NotSet(f"{reason}, after {WAIT_SECONDS // 60} minutes")
            print(f"What to Test: {reason} yet, trying again", flush=True)
        time.sleep(POLL_SECONDS)


def main() -> int:
    try:
        print(run())
    except Exception as error:  # the build is uploaded: a missing text must never fail the release
        known = isinstance(error, (NotSet, apple.SigningError))
        print(f"WARNING: What to Test is not set, fill it in App Store Connect: {error if known else type(error).__name__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
