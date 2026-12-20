#!/usr/bin/env python3
"""Revoke the throwaway development certificates one hosted Apple release run created.

Why: `xcodebuild archive -allowProvisioningUpdates` with automatic signing makes Xcode create an
"Apple Development: Created via API" certificate on a fresh GitHub-hosted runner on EVERY run, whose private key
dies with the runner. Apple caps the certificates of an account, so after enough releases every archive fails with
"Your account has reached the maximum number of certificates".

A self-hosted Mac has the same problem: the release job makes its temporary signing keychain the only one, so Xcode
puts the new private key there, and it is deleted with that keychain.

What this revokes, and nothing else: a certificate that (1) is in this runner's own keychains (the private key that
Xcode generated is here), (2) is named "Created via API" and (3) is a DEVELOPMENT / IOS_DEVELOPMENT certificate
on the App Store Connect side. A certificate of the owner, or one that another run created on another runner, is not
in this runner's keychains and is never looked at. On a self-hosted Mac only this run's temporary signing keychain is
read, never the owner's own keychains; without it nothing is revoked. A failure never fails the release: it prints one fixed warning line.

No key, serial, certificate id or provider text is ever printed: only the fixed counts below.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import apple_credential_preflight as preflight
import apple_signing_keychain as keychain_step
import repository_apple_physical_device as signing

API_URL = preflight.API_URL
THROWAWAY_NAME = "Created via API"
DEVELOPMENT_TYPES = frozenset(("DEVELOPMENT", "IOS_DEVELOPMENT"))
MAX_CERTIFICATES = 50


class NotAdmitted(RuntimeError):
    pass


def admission() -> Path:
    if os.environ.get("RUNNER_OS") != "macOS" or os.environ.get("RUNNER_ENVIRONMENT") not in ("github-hosted", "self-hosted"):
        raise NotAdmitted("not a macOS runner")
    root = Path(os.environ.get("RUNNER_TEMP", ""))
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise NotAdmitted("runner temp invalid")
    return root


def keychains(root: Path) -> list[str] | None:
    """The keychains to read: [] for the runner's own search list, None when nothing may be read."""
    if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
        return []
    keychain = keychain_step.static_directory(root) / keychain_step.KEYCHAIN_NAME
    if not keychain.is_file() or keychain.is_symlink():
        return None
    return [str(keychain)]


def local_serials(search: list[str]) -> list[str]:
    """Serial numbers of the 'Created via API' certificates in these keychains."""
    pem = subprocess.run(
        ["security", "find-certificate", "-a", "-c", THROWAWAY_NAME, "-p", *search],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=False,
    ).stdout.decode("ascii", "ignore")
    serials: list[str] = []
    for block in re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, flags=re.S):
        out = subprocess.run(
            ["openssl", "x509", "-noout", "-serial"], input=block.encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=False,
        ).stdout.decode("ascii", "ignore")
        match = re.fullmatch(r"serial=([0-9A-Fa-f]{1,64})\s*", out)
        if match:
            # The API compares the unsigned hex form: openssl prints a leading zero nibble the API does not.
            canonical = signing._canonical_certificate_serial(match.group(1))
            if canonical not in serials:
                serials.append(canonical)
    return serials[:MAX_CERTIFICATES]


def _request(method: str, url: str, jwt: str) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + jwt, "Accept": "application/json"}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), preflight.NoRedirect())
    try:
        with opener.open(request, timeout=20) as response:
            return response.status, response.read(128 * 1024 + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, b""


def throwaway_certificate_id(jwt: str, serial: str, request=_request) -> str | None:
    """The App Store Connect id of the certificate with this serial, only when it is a throwaway development one."""
    query = urllib.parse.urlencode({"filter[serialNumber]": serial})
    status, body = request("GET", API_URL + "?" + query, jwt)
    if status != 200 or len(body) > 128 * 1024:
        return None
    try:
        data = json.loads(body)["data"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        return None
    item = data[0]
    attributes = item.get("attributes")
    identifier = item.get("id")
    if not isinstance(attributes, dict) or not isinstance(identifier, str):
        return None
    if re.fullmatch(r"[A-Za-z0-9]{1,40}", identifier) is None:
        return None
    if attributes.get("certificateType") not in DEVELOPMENT_TYPES:
        return None
    if THROWAWAY_NAME not in str(attributes.get("name", "")) + str(attributes.get("displayName", "")):
        return None
    return identifier


def run(root: Path, *, serials=local_serials, request=_request, make_jwt=preflight._jwt) -> tuple[int, int]:
    """Returns (revoked, failed). Never raises for a provider or credential problem."""
    key_path = root / "central-apple-testflight" / "AuthKey.p8"
    key_id = os.environ.get("CI_APPLE_TESTFLIGHT_KEY_ID", "")
    issuer = os.environ.get("CI_APPLE_TESTFLIGHT_ISSUER_ID", "")
    if not key_path.is_file() or key_path.is_symlink() or not key_id or not issuer:
        return 0, 0
    search = keychains(root)
    if search is None:
        return 0, 0
    found = serials(search)
    if not found:
        return 0, 0
    work = Path(tempfile.mkdtemp(prefix="central-apple-devcert-", dir=root))
    try:
        os.chmod(work, 0o700)
        private_key = work / "AuthKey.p8"
        shutil.copyfile(key_path, private_key)
        os.chmod(private_key, 0o600)
        jwt = make_jwt(private_key, key_id, issuer)
        revoked = failed = 0
        for serial in found:
            identifier = throwaway_certificate_id(jwt, serial, request)
            if identifier is None:
                continue
            status, _ = request("DELETE", API_URL + "/" + identifier, jwt)
            if status in (200, 204):
                revoked += 1
            else:
                failed += 1
        return revoked, failed
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    try:
        root = admission()
    except NotAdmitted:
        print("APPLE_DEV_CERT_CLEANUP=SKIPPED")
        return 0
    try:
        revoked, failed = run(root)
    except Exception:  # never fail a release over cleanup; the reason is not printed (it could carry a value)
        print("APPLE_DEV_CERT_CLEANUP=WARNING")
        return 0
    print(f"APPLE_DEV_CERT_CLEANUP=DONE revoked={revoked} failed={failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
