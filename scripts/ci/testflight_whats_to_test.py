#!/usr/bin/env python3
"""Set "What to Test" (betaBuildLocalizations, en-US) of the builds one TestFlight lane run uploaded.

`validate` runs before the build: the notes of the release must exist and pass the content rules, or the release stops
before any upload. `apply` runs after the upload: for each `*.xcarchive` the product's release script left in
CI_APPLE_TESTFLIGHT_TEMP_DIR it reads bundle id, version, build and platform from the archive, waits for the build to be
processed in App Store Connect, then writes the notes and reads them back. The API key is the lane's own
(CI_APPLE_TESTFLIGHT_AUTH_KEY_PATH, _KEY_ID, _ISSUER_ID). The Beta App Description and the feedback email are never touched.
Nothing secret or read from the product is printed except the fixed lines below.

options.testflight_notes = "skip" in the request options opts a caller out (documented in docs/ci-conventions/changelog.md).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import apple_credential_preflight as preflight
import changelog_notes as changelog

API = "https://api.appstoreconnect.apple.com/v1"
LOCALE = "en-US"
PLATFORMS = {"iPhoneOS": "IOS", "MacOSX": "MAC_OS", "AppleTVOS": "TV_OS", "XROS": "VISION_OS"}
POLL_SECONDS = 30
WAIT_SECONDS = 45 * 60


class NotesError(Exception):
    pass


def opted_out(options_raw: str) -> bool:
    try:
        options = json.loads(options_raw or "{}")
    except ValueError:
        raise NotesError("request options are not one JSON object") from None
    if not isinstance(options, dict):
        raise NotesError("request options are not one JSON object")
    value = options.get("testflight_notes", "required")
    if value not in ("required", "skip"):
        raise NotesError("options.testflight_notes must be 'required' or 'skip'")
    return value == "skip"


def release_notes(changelog_path: Path, version: str, build: str) -> str:
    """Tag-driven: the section of this release. Manual (no version): the Unreleased section."""
    try:
        text, cut = changelog.notes(changelog_path, version or None, build or None)
    except changelog.ChangelogError as error:
        raise NotesError(str(error)) from None
    if cut:
        print(f"TestFlight notes exceed {changelog.LIMIT} characters and are cut at a whole line", file=sys.stderr)
    return text


def archive_identity(archive: Path) -> dict:
    """Bundle id, version, build and API platform of one archive (Xcode's own Info.plist files)."""
    try:
        outer = plistlib.loads((archive / "Info.plist").read_bytes())["ApplicationProperties"]
        app = archive / "Products" / outer["ApplicationPath"]
        inner_path = next(p for p in (app / "Info.plist", app / "Contents" / "Info.plist") if p.is_file())
        inner = plistlib.loads(inner_path.read_bytes())
        platform = next(PLATFORMS[name] for name in inner.get("CFBundleSupportedPlatforms", []) if name in PLATFORMS)
        return {"bundle_id": outer["CFBundleIdentifier"], "version": outer["CFBundleShortVersionString"],
                "build": outer["CFBundleVersion"], "platform": platform}
    except (OSError, KeyError, StopIteration, ValueError, TypeError, plistlib.InvalidFileException):
        raise NotesError("an archive of this release has no readable bundle identity") from None


class Api:
    def __init__(self, jwt: str, request=None):
        self.jwt = jwt
        self.request = request or self._request

    def _request(self, method: str, url: str, body: bytes | None) -> tuple[int, bytes]:
        request = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": "Bearer " + self.jwt, "Accept": "application/json", "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), preflight.NoRedirect())
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read(1024 * 1024)
        except urllib.error.HTTPError as error:
            return error.code, b""  # never print provider text
        except (urllib.error.URLError, OSError, TimeoutError):
            return 0, b""

    def call(self, method: str, path: str, query: dict | None = None, payload: dict | None = None) -> dict:
        url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        status, raw = self.request(method, url, json.dumps(payload).encode() if payload is not None else None)
        if status not in (200, 201, 204):
            raise NotesError(f"App Store Connect {method} {path.split('/')[1]} answered HTTP {status or 'no response'}")
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise NotesError("App Store Connect answered something that is not JSON") from None


def find_build(api: Api, identity: dict, *, sleep=time.sleep, clock=time.monotonic) -> str:
    """The id of the processed build; waits while it is processing."""
    apps = api.call("GET", "/apps", {"filter[bundleId]": identity["bundle_id"], "limit": "2"})["data"]
    if len(apps) != 1:
        raise NotesError("the bundle id of the archive does not name exactly one App Store Connect app")
    deadline = clock() + WAIT_SECONDS
    while True:
        builds = api.call("GET", "/builds", {
            "filter[app]": apps[0]["id"], "filter[version]": identity["build"],
            "filter[preReleaseVersion.version]": identity["version"],
            "filter[preReleaseVersion.platform]": identity["platform"], "limit": "1"})["data"]
        if builds:
            state = builds[0]["attributes"].get("processingState")
            if state == "VALID":
                return builds[0]["id"]
            if state in ("FAILED", "INVALID"):
                raise NotesError(f"the uploaded build was {state.lower()} by App Store Connect processing")
        if clock() >= deadline:
            raise NotesError("the uploaded build was not processed in time")
        sleep(POLL_SECONDS)


def set_whats_new(api: Api, build_id: str, text: str) -> None:
    existing = api.call("GET", f"/builds/{build_id}/betaBuildLocalizations", {"limit": "50"})["data"]
    current = [item for item in existing if item["attributes"].get("locale") == LOCALE]
    if current:
        api.call("PATCH", f"/betaBuildLocalizations/{current[0]['id']}", payload={
            "data": {"type": "betaBuildLocalizations", "id": current[0]["id"], "attributes": {"whatsNew": text}}})
    else:
        api.call("POST", "/betaBuildLocalizations", payload={"data": {
            "type": "betaBuildLocalizations", "attributes": {"locale": LOCALE, "whatsNew": text},
            "relationships": {"build": {"data": {"type": "builds", "id": build_id}}}}})
    again = api.call("GET", f"/builds/{build_id}/betaBuildLocalizations", {"limit": "50"})["data"]
    if not any(i["attributes"].get("locale") == LOCALE and i["attributes"].get("whatsNew") == text for i in again):
        raise NotesError("What to Test did not read back as written")


def apply(changelog_path: Path, version: str, build: str, temp: Path, *, api: Api | None = None,
          sleep=time.sleep, clock=time.monotonic) -> int:
    archives = sorted(p for p in temp.glob("*.xcarchive") if p.is_dir())
    if not archives:
        raise NotesError("no *.xcarchive in CI_APPLE_TESTFLIGHT_TEMP_DIR: the release script must archive there")
    identities = [archive_identity(a) for a in archives]
    for identity in identities:
        if build and identity["build"] != build or version and identity["version"] != version:
            raise NotesError("an archive does not carry the release version and build")
    text = release_notes(changelog_path, version, build)
    if api is None:
        key_id, issuer = os.environ["CI_APPLE_TESTFLIGHT_KEY_ID"], os.environ["CI_APPLE_TESTFLIGHT_ISSUER_ID"]
        work = Path(tempfile.mkdtemp(prefix="central-testflight-notes-", dir=temp))
        try:
            os.chmod(work, 0o700)
            key = work / "AuthKey.p8"
            shutil.copyfile(os.environ["CI_APPLE_TESTFLIGHT_AUTH_KEY_PATH"], key)
            os.chmod(key, 0o600)
            try:
                api = Api(preflight._jwt(key, key_id, issuer))
            except (ValueError, RuntimeError, OSError):
                raise NotesError("the App Store Connect credential is invalid") from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
    for identity in identities:
        set_whats_new(api, find_build(api, identity, sleep=sleep, clock=clock), text)
        print(f"TESTFLIGHT_WHATS_TO_TEST=SET platform={identity['platform']} characters={len(text)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("phase", choices=("validate", "apply"))
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    args = parser.parse_args(argv)
    version = os.environ.get("CI_APPLE_TESTFLIGHT_RELEASE_VERSION", "")
    build = os.environ.get("CI_APPLE_TESTFLIGHT_BUILD_NUMBER", "")
    try:
        if opted_out(os.environ.get("CI_REQUEST_OPTIONS", "{}")):
            print("TESTFLIGHT_WHATS_TO_TEST=SKIPPED (options.testflight_notes=skip)")
            return 0
        if args.phase == "validate":
            text = release_notes(args.changelog, version, build)
            print(f"TESTFLIGHT_WHATS_TO_TEST=READY characters={len(text)}")
            return 0
        return apply(args.changelog, version, build, Path(os.environ.get("CI_APPLE_TESTFLIGHT_TEMP_DIR", "")))
    except NotesError as error:
        print(f"TestFlight What to Test: {error}", file=sys.stderr)
        return 1
    except (KeyError, IndexError, TypeError):
        print("TestFlight What to Test: a required variable or App Store Connect field is missing", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
