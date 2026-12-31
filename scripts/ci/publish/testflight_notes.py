#!/usr/bin/env python3
"""Fill "What to Test" of the TestFlight build that testflight.sh has just uploaded (CW#1339).

The text is the release's notes of Agent State, which come with the job (`notes` of CI_OPTIONS_JSON); it goes into the app's
primary language. App Store Connect takes it as soon as it lists the build, so this waits for that, writes and reads back.

It never fails a release: whatever goes wrong is one WARNING line and exit 0. The App Store Connect key is used for this
text only. Env: CI_OUT, CI_OPTIONS_JSON, CI_ALTOOL_TYPE, APP_STORE_CONNECT_*.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import time
from urllib.parse import urlencode
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apple_manual_signing as apple  # noqa: E402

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


def release_notes() -> str:
    text = str(json.loads(os.environ.get("CI_OPTIONS_JSON") or "{}").get("notes") or "").strip()
    if not text:
        raise NotSet("the job has no release notes")
    if len(text) > MAX_TEXT:
        raise NotSet(f"the release notes have {len(text)} characters, App Store Connect takes {MAX_TEXT}")
    return text


def call(method: str, path: str, body: dict | None = None) -> dict:
    with tempfile.TemporaryDirectory() as temporary:  # a token lasts ten minutes, less than the wait
        jwt = apple.token(Path(temporary))
    status, content = apple.request(method, f"{apple.API}/{path}", jwt, None if body is None else json.dumps(body).encode())
    if status in (200, 201):
        return json.loads(content)
    what = f"App Store Connect answered HTTP {status} to {method} {path.split('?')[0].split('/')[0]}"
    raise (NotSet if status in (401, 403) else NotYet)(what)


def set_text(bundle: str, version: str, number: str, platform: str, text: str) -> str:
    """Write the text and read it back; the language it is in."""
    app = next((a for a in call("GET", "apps?" + urlencode({"filter[bundleId]": bundle}))["data"]
                if a["attributes"]["bundleId"] == bundle), None)
    if app is None:
        raise NotSet(f"App Store Connect has no app {bundle}")
    builds = call("GET", "builds?" + urlencode({
        "filter[app]": app["id"], "filter[version]": number, "filter[preReleaseVersion.version]": version,
        "filter[preReleaseVersion.platform]": platform, "limit": 1}))["data"]
    if not builds:
        raise NotYet("App Store Connect does not list the build")
    build, locale = builds[0]["id"], app["attributes"]["primaryLocale"]

    def current() -> dict | None:
        rows = call("GET", f"builds/{build}/betaBuildLocalizations")["data"]
        return next((row for row in rows if row["attributes"]["locale"] == locale), None)

    def holds(row: dict | None) -> bool:
        return row is not None and (row["attributes"]["whatsNew"] or "").strip() == text

    row = current()
    if holds(row):
        return locale
    data = {"type": "betaBuildLocalizations", "attributes": {"whatsNew": text}}
    if row:
        data["id"] = row["id"]
        call("PATCH", f"betaBuildLocalizations/{row['id']}", {"data": data})
    else:
        data["attributes"]["locale"] = locale
        data["relationships"] = {"build": {"data": {"type": "builds", "id": build}}}
        call("POST", "betaBuildLocalizations", {"data": data})
    if not holds(current()):
        raise NotYet(f"App Store Connect does not show the written text ({locale})")
    return locale


def run() -> str:
    text = release_notes()
    bundle, version, number = uploaded_build(Path(os.environ["CI_OUT"]))
    platform = PLATFORMS[os.environ.get("CI_ALTOOL_TYPE") or "ios"]
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            locale = set_text(bundle, version, number, platform, text)
            return f"What to Test of {version} ({number}) is set and read back: {locale}"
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
