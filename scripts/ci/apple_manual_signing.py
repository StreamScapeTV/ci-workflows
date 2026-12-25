#!/usr/bin/env python3
"""Archive and export a Flutter Runner with manual signing: ``apple_manual_signing.py <ios|macos> <export dir> [archive args]``.

Manual signing uses only what is already there, so Xcode can create nothing in the Apple account: the Apple Distribution
identity of ``CI_SIGNING_KEYCHAIN`` and an App Store provisioning profile for exactly that certificate, taken from the
App Store Connect API (``APP_STORE_CONNECT_*``) or created under this script's own name. No certificate is ever created,
changed or revoked here. xcodebuild gets no account and no API key.

The manual settings go into the checked-out project's Runner target (Release) for the run only, because a setting on the
xcodebuild command line also reaches pods and Swift package targets, which refuse a provisioning profile.
Nothing from the API, the keychain or a profile is printed.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import apple_credential_preflight as preflight
import log_redact
import repository_apple_physical_device as signing

API = "https://api.appstoreconnect.apple.com/v1"
MAX_RESPONSE = 4 * 1024 * 1024
TARGET = "Runner"
PROFILE_TYPES = {"ios": "IOS_APP_STORE", "macos": "MAC_APP_STORE"}
SDKS = {"ios": "iphoneos*", "macos": "macosx*"}
PROFILE_SUFFIXES = {"ios": ".mobileprovision", "macos": ".provisionprofile"}
# Xcode 16 and later read the first folder, older ones the second.
PROFILE_FOLDERS = ("Library/Developer/Xcode/UserData/Provisioning Profiles", "Library/MobileDevice/Provisioning Profiles")
CERTIFICATE = "Apple Distribution"
INSTALLERS = ("3rd Party Mac Developer Installer", "Mac Installer Distribution")
TEST_PRODUCTS = ("com.apple.product-type.bundle.unit-test", "com.apple.product-type.bundle.ui-testing")


class SigningError(RuntimeError):
    """A release cannot be signed; the message is fixed text with no private value."""


def request(method: str, url: str, jwt: str, body: bytes | None = None) -> tuple[int, bytes]:
    headers = {"Authorization": "Bearer " + jwt, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), preflight.NoRedirect())
    try:
        with opener.open(urllib.request.Request(url, data=body, headers=headers, method=method), timeout=30) as response:
            return response.status, response.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, b""


class Store:
    """The few App Store Connect calls this needs."""

    def __init__(self, jwt: str, send=request):
        self.jwt, self.send = jwt, send

    def call(self, method: str, path: str, expected: int = 200, body: dict | None = None):
        status, content = self.send(method, API + path, self.jwt, None if body is None else json.dumps(body).encode())
        what = f"App Store Connect {method} {path.split('?')[0].split('/')[1]}"
        if status != expected or len(content) > MAX_RESPONSE:
            raise SigningError(f"{what} failed (HTTP {status})")
        if not content:
            return None
        try:
            return json.loads(content)["data"]
        except (ValueError, KeyError, TypeError):
            raise SigningError(f"{what} gave an unreadable answer") from None


def _id(item: dict) -> str:
    identifier = str(item.get("id", ""))
    if re.fullmatch(r"[A-Za-z0-9-]{1,64}", identifier) is None:
        raise SigningError("App Store Connect gave an invalid id")
    return identifier


def _serial(item: dict) -> str:
    value = str(item.get("attributes", {}).get("serialNumber", ""))
    return signing._canonical_certificate_serial(value) if re.fullmatch(r"[0-9A-Fa-f]{1,64}", value) else ""


def profile_name(bundle: str, platform: str) -> str:
    return f"ci-workflows App Store {platform} {bundle}"


def app_store_profile(store: Store, bundle: str, platform: str, serial: str) -> dict:
    """Attributes of an active App Store profile of ``bundle`` whose one certificate has ``serial``; made if none is."""
    query = urllib.parse.urlencode({"filter[identifier]": bundle, "limit": 200})
    records = [r for r in store.call("GET", f"/bundleIds?{query}") if r.get("attributes", {}).get("identifier") == bundle]
    if not records:
        raise SigningError(f"no bundle id record for {bundle} in the Apple account; register it (Identifiers) first")
    record, kind, name = _id(records[0]), PROFILE_TYPES[platform], profile_name(bundle, platform)
    stale = []
    for profile in store.call("GET", f"/bundleIds/{record}/profiles?limit=200"):
        attributes = profile.get("attributes", {})
        if attributes.get("profileType") != kind:
            continue
        if attributes.get("profileState") == "ACTIVE":
            certificates = store.call("GET", f"/profiles/{_id(profile)}/certificates?limit=200")
            if [_serial(c) for c in certificates] == [serial]:
                return attributes
        if attributes.get("name") == name:
            stale.append(_id(profile))
    found = store.call("GET", "/certificates?" + urllib.parse.urlencode({"filter[serialNumber]": serial}))
    matching = [c for c in found if _serial(c) == serial]
    if len(matching) != 1:
        raise SigningError("the imported Apple Distribution certificate is not in this App Store Connect account")
    for identifier in stale:  # only a profile this script named: its certificate or state is no longer usable
        store.call("DELETE", f"/profiles/{identifier}", expected=204)
    created = store.call("POST", "/profiles", expected=201, body={"data": {
        "type": "profiles", "attributes": {"name": name, "profileType": kind},
        "relationships": {"bundleId": {"data": {"type": "bundleIds", "id": record}},
                          "certificates": {"data": [{"type": "certificates", "id": _id(matching[0])}]}}}})
    return created["attributes"]


def distribution_identity(keychain: Path, command) -> tuple[str, str]:
    """(team, certificate serial) of the one Apple Distribution identity in the signing keychain."""
    listed = command(["security", "find-identity", "-v", "-p", "codesigning", str(keychain)])
    found = [digest for digest, name in signing._identity_records(listed) if name.startswith(CERTIFICATE + ": ")]
    if len(found) != 1:
        raise SigningError(f"the signing keychain must hold exactly one {CERTIFICATE} identity")
    return signing._imported_certificate_metadata(keychain, found[0], command=command)


def installer_certificate(keychain: Path, command) -> str:
    listed = command(["security", "find-identity", "-v", "-p", "basic", str(keychain)]).decode("utf-8", "replace")
    for name in INSTALLERS:
        if f'"{name}: ' in listed:
            return name
    raise SigningError("no installer certificate (3rd Party Mac Developer Installer) is in the signing keychain: "
                       "the macOS package cannot be signed")


def signed_target(project: dict) -> dict:
    """The Runner application target; any other target that would need its own profile stops the release."""
    objects = project["objects"]
    targets = [objects[key] for key in objects[project["rootObject"]]["targets"]]
    signed = [t for t in targets if t.get("isa") == "PBXNativeTarget" and t.get("productType") not in TEST_PRODUCTS]
    if [(t.get("name"), t.get("productType")) for t in signed] != [(TARGET, "com.apple.product-type.application")]:
        raise SigningError("only one signed target, the Runner application, is supported (no app extensions)")
    return signed[0]


def manual_project(content: bytes, platform: str, profile: str, team: str) -> bytes:
    """The project (XML property list) with manual signing in the Runner target's Release configuration only."""
    project = plistlib.loads(content)
    objects = project["objects"]
    configurations = objects[signed_target(project)["buildConfigurationList"]]["buildConfigurations"]
    release = [objects[key] for key in configurations if objects[key]["name"] == "Release"]
    if len(release) != 1:
        raise SigningError("the Runner target has no Release configuration")
    settings = release[0]["buildSettings"]
    values = {"CODE_SIGN_STYLE": "Manual", "CODE_SIGN_IDENTITY": CERTIFICATE, "DEVELOPMENT_TEAM": team,
              "PROVISIONING_PROFILE_SPECIFIER": profile}
    for key in [k for k in settings if k.split("[")[0] in (*values, "PROVISIONING_PROFILE")]:
        del settings[key]
    settings.update(values)
    settings[f"CODE_SIGN_IDENTITY[sdk={SDKS[platform]}]"] = CERTIFICATE
    return plistlib.dumps(project)


def export_options(content: bytes, bundle: str, profile: str, team: str, installer: str | None) -> bytes:
    options = plistlib.loads(content)
    # only ever write the file: publish/testflight.sh uploads it, and a release check must not (NS-50.16)
    options.update(destination="export", signingStyle="manual", signingCertificate=CERTIFICATE, teamID=team,
                   provisioningProfiles={bundle: profile})
    if installer:
        options["installerSigningCertificate"] = installer
    return plistlib.dumps(options)


def install_profile(content: bytes, uuid: str, platform: str, homes: list[Path], written: list[Path]) -> None:
    """Into the profile folders of the stage's HOME and the runner's own; ``written`` gets the files to remove."""
    if re.fullmatch(r"[0-9A-Fa-f-]{36}", uuid) is None or not content:
        raise SigningError("App Store Connect gave an unusable profile")
    for home in dict.fromkeys(homes):
        for folder in PROFILE_FOLDERS:
            path = home / folder / (uuid + PROFILE_SUFFIXES[platform])
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                written.append(path)
                path.write_bytes(content)


def _run(arguments: list[str]) -> None:
    subprocess.run(arguments, check=True)


def build(platform: str, export: str, extra: list[str], *, store: Store, keychain: Path, out: Path, homes: list[Path],
          command=preflight._call, xcodebuild=_run) -> None:
    project = Path(platform) / "Runner.xcodeproj" / "project.pbxproj"
    original = project.read_bytes()
    readable = command(["plutil", "-convert", "xml1", "-o", "-", str(project)])
    signed_target(plistlib.loads(readable))
    team, serial = distribution_identity(keychain, command)
    installer = installer_certificate(keychain, command) if platform == "macos" else None
    settings = json.loads(command(["xcodebuild", "-showBuildSettings", "-json", "-project", str(project.parent),
                                   "-target", TARGET, "-configuration", "Release"], timeout=600))
    bundle = str(settings[0]["buildSettings"].get("PRODUCT_BUNDLE_IDENTIFIER", ""))
    if re.fullmatch(r"[A-Za-z0-9.-]+", bundle) is None:
        raise SigningError("the Runner target has no bundle id")
    profile = app_store_profile(store, bundle, platform, serial)
    name = str(profile.get("name", ""))
    options = export_options((Path(platform) / "ExportOptions.plist").read_bytes(), bundle, name, team, installer)
    written: list[Path] = []
    try:
        install_profile(base64.b64decode(profile.get("profileContent", "")), str(profile.get("uuid", "")), platform,
                        homes, written)
        project.write_bytes(manual_project(readable, platform, name, team))
        with tempfile.TemporaryDirectory() as temporary:
            plist = Path(temporary) / "ExportOptions.plist"
            plist.write_bytes(options)
            archive = str(out / "Runner.xcarchive")
            xcodebuild(["xcodebuild", "archive", "-workspace", f"{platform}/Runner.xcworkspace", "-scheme", TARGET,
                        "-configuration", "Release", *extra, "-archivePath", archive,
                        f"OTHER_CODE_SIGN_FLAGS=--keychain {keychain}"])
            xcodebuild(["xcodebuild", "-exportArchive", "-archivePath", archive, "-exportOptionsPlist", str(plist),
                        "-exportPath", export])
    finally:
        project.write_bytes(original)
        for path in written:
            path.unlink(missing_ok=True)


def token(directory: Path) -> str:
    """A JWT for the API key; the key is in ``directory`` only while it is made."""
    try:
        key = base64.b64decode("".join(os.environ["APP_STORE_CONNECT_API_KEY_P8_BASE64"].split()), validate=True)
        log_redact.register(key.decode("utf-8", "replace"))  # the decoded key (NS-37.12)
        preflight._write_secret(directory / "api.p8", key, limit=preflight.MAX_P8_BYTES)
        return preflight._jwt(directory / "api.p8", os.environ["APP_STORE_CONNECT_KEY_ID"],
                              os.environ["APP_STORE_CONNECT_ISSUER_ID"])
    except (KeyError, ValueError, RuntimeError, OSError):
        raise SigningError("the App Store Connect API key (APP_STORE_CONNECT_*) is missing or unusable") from None


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in PROFILE_TYPES:
        return 2
    try:
        with tempfile.TemporaryDirectory() as temporary:
            jwt = token(Path(temporary))
        build(argv[0], argv[1], argv[2:], store=Store(jwt), keychain=Path(os.environ["CI_SIGNING_KEYCHAIN"]),
              out=Path(os.environ["CI_OUT"]), homes=[Path(os.environ["HOME"]), Path(pwd.getpwuid(os.getuid()).pw_dir)])
    except (SigningError, signing.DeviceError) as exc:
        print(f"Apple manual signing: {exc}", file=sys.stderr)
        return 1
    except preflight.CommandFailed:
        print("Apple manual signing: a keychain, project or build settings command failed", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError:
        print("Apple manual signing: xcodebuild failed (see above)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
