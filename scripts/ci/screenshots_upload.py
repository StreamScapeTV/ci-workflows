#!/usr/bin/env python3
"""Upload the pictures of a screenshots run to the bucket (Agent State NS-55.3 and 55.4).

    screenshots_upload.py OUT_DIR [--whole] [--project P] [--commit SHA] [--issue KEY]
    screenshots_upload.py --check [--project P]

``OUT_DIR/<device>/<route>.png`` goes to ``screenshots/<project>/<device>/<route>.png``; the picture that was there goes
to the same path below ``screenshots-previous/`` first, and ``screenshots/<project>/<device>/index.json`` names each
picture's commit and time. ``--whole``: the run drew every screen, so the pictures of screens it did not draw are moved
to ``screenshots-previous/``. A device without a picture in OUT_DIR is not touched.

The pictures of an issue (--issue, else ``screenshot_issue`` of CI_OPTIONS_JSON) lie below
``screenshots/<project>/issues/<KEY>/<device>/``, their index.json and the copy before (``previous/``) beside them. They
never replace those of the integration branch, and --whole moves nothing there.

``--check`` writes one small object below each of the two folders, reads it, copies it and deletes both, so a key that
may not do this is known before a long drawing.

The bucket holds other things too (logs, releases): every key written, copied or deleted here begins with
``screenshots/`` or ``screenshots-previous/``, and nothing is ever listed. The bucket and its key are the transport ones:
S3_ENDPOINT, S3_BUCKET, S3_REGION (else us-east-1), S3_GITHUB_TRANSPORT_ACCESS_KEY and S3_GITHUB_TRANSPORT_SECRET_KEY;
none of them is printed.
The project is --project, else ``project`` of CI_OPTIONS_JSON, else the name of the origin repository.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import hmac
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path

DEVICES = ("iphone", "ipad", "android-phone", "android-tablet", "macos", "windows", "linux", "web")
CURRENT, PREVIOUS = "screenshots", "screenshots-previous"
# One part of a route: a name or a [value], the last one with its state after @ and the shot of a step after a second @.
PART = re.compile(r"(?!\.)[A-Za-z0-9_.\[\]-]+(@[A-Za-z0-9_-]+){0,2}")
NAME = re.compile(r"(?!\.)[A-Za-z0-9_.-]+")
ISSUE = re.compile(r"(?!\.)[A-Za-z0-9_.#-]{1,64}")
TRIES = 3


class UploadError(Exception):
    """A message that holds no address, no bucket name and no key."""

    def __init__(self, message: str, denied: bool = False) -> None:
        super().__init__(message)
        # The reply was 403 AccessDenied, which S3 also says for an object that is not there to a key that may not list.
        self.denied = denied


def sign(method: str, path: str, headers: dict, body_hash: str, region: str, key_id: str, secret: str) -> str:
    """The Authorization header of AWS signature version 4 for S3; ``headers`` hold host and x-amz-date."""
    names = sorted(headers, key=str.lower)
    canonical = "\n".join([method, path, "", "".join(f"{n.lower()}:{headers[n].strip()}\n" for n in names),
                           ";".join(n.lower() for n in names), body_hash])
    date = headers["x-amz-date"]
    scope = f"{date[:8]}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = f"AWS4{secret}".encode()
    for part in (date[:8], region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return (f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, "
            f"SignedHeaders={';'.join(n.lower() for n in names)}, Signature={signature}")


class Bucket:
    """The four calls the upload needs, path style, below the two screenshot folders only."""

    def __init__(self, environ) -> None:
        missing = [n for n in ("S3_ENDPOINT", "S3_BUCKET", "S3_GITHUB_TRANSPORT_ACCESS_KEY",
                               "S3_GITHUB_TRANSPORT_SECRET_KEY") if not environ.get(n, "").strip()]
        if missing:
            raise UploadError(f"not set: {', '.join(missing)}")
        endpoint = environ["S3_ENDPOINT"].strip()
        url = urllib.parse.urlsplit(endpoint if "://" in endpoint else f"https://{endpoint}")
        self.secure, self.host, self.base = url.scheme != "http", url.netloc, url.path.rstrip("/")
        self.name = environ["S3_BUCKET"].strip()
        self.region = environ.get("S3_REGION", "").strip() or "us-east-1"
        self.key_id = environ["S3_GITHUB_TRANSPORT_ACCESS_KEY"].strip()
        self.secret = environ["S3_GITHUB_TRANSPORT_SECRET_KEY"].strip()

    def path(self, key: str) -> str:
        if not key.startswith((f"{CURRENT}/", f"{PREVIOUS}/")) or ".." in key.split("/") or "" in key.split("/"):
            raise UploadError("refused a key outside the screenshot folders")
        return urllib.parse.quote(f"{self.base}/{self.name}/{key}", safe="/-_.~")

    def call(self, method: str, key: str, body: bytes = b"", extra: dict | None = None, missing_ok: bool = False):
        """The reply's body; None for an object that is not there when ``missing_ok``."""
        path, body_hash = self.path(key), hashlib.sha256(body).hexdigest()
        for attempt in range(1, TRIES + 1):
            now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            headers = {"host": self.host, "x-amz-content-sha256": body_hash, "x-amz-date": now, **(extra or {})}
            headers["Authorization"] = sign(method, path, headers, body_hash, self.region, self.key_id, self.secret)
            connection = (http.client.HTTPSConnection if self.secure else http.client.HTTPConnection)(self.host, timeout=60)
            try:
                connection.request(method, path, body=body or None, headers={**headers, "Content-Length": str(len(body))})
                reply = connection.getresponse()
                status, data = reply.status, reply.read()
            except (OSError, http.client.HTTPException) as error:
                status, data = 0, type(error).__name__.encode()
            finally:
                connection.close()
            # A copy can answer 200 and hold an error.
            failed = status >= 300 or status == 0 or ("x-amz-copy-source" in headers and b"<Error>" in data)
            if not failed:
                return data
            if status == 404 and missing_ok and b"NoSuchBucket" not in data:
                return None
            if attempt == TRIES or 300 <= status < 500:
                code = re.search(rb"<Code>([A-Za-z0-9]+)</Code>", data)
                why = code.group(1).decode() if code else data.decode() if status == 0 else ""
                operation = "COPY" if "x-amz-copy-source" in headers else method
                raise UploadError(f"{operation} {key}: {status or 'no answer'} {why}".rstrip(),
                                  denied=status == 403 and why == "AccessDenied")
            time.sleep(attempt)

    def copy(self, source: str, target: str, known: bool) -> None:
        """Keep ``source`` at ``target``; a source that is not there is nothing to keep. ``known``: the index names the
        source. A refusal of one it does not name is that of a missing object; a write that is refused fails anyway."""
        try:
            self.call("PUT", target, extra={"x-amz-copy-source": self.path(source)[len(self.base):]}, missing_ok=True)
        except UploadError as error:
            if known or not error.denied:
                raise

    def put(self, key: str, body: bytes, kind: str) -> None:
        digest = base64.b64encode(hashlib.md5(body).digest()).decode()
        self.call("PUT", key, body, {"content-md5": digest, "content-type": kind})


def safe_picture(route: str) -> bool:
    parts = route.split("/")
    return route.endswith(".png") and all(PART.fullmatch(p) for p in [*parts[:-1], parts[-1][:-4]])


def pictures_of(folder: Path) -> dict:
    """The pictures of one device: route file to local file. A name that is no route fails."""
    found = {}
    for file in sorted(folder.rglob("*.png")):
        route = file.relative_to(folder).as_posix()
        if file.is_symlink() or not safe_picture(route):
            raise UploadError(f"{folder.name}/{route} is not the path of a route")
        found[route] = file
    return found


def folders(project: str, device: str, issue: str) -> tuple[str, str]:
    """The folder of the newest pictures of a device and that of the ones before."""
    if issue:
        current = f"{CURRENT}/{project}/issues/{issue}/{device}"
        return current, f"{current}/previous"
    return f"{CURRENT}/{project}/{device}", f"{PREVIOUS}/{project}/{device}"


def upload_device(bucket, project: str, device: str, pictures: dict, commit: str, whole: bool, issue: str) -> None:
    current, previous = folders(project, device, issue)
    refused = None
    try:
        raw = bucket.call("GET", f"{current}/index.json", missing_ok=True)
    except UploadError as error:
        if not error.denied:
            raise
        # Not there yet, or a key that is refused: the first write to the folder tells which.
        raw, refused = None, error
    try:
        index = dict(json.loads(raw)["pictures"]) if raw else {}
    except (ValueError, KeyError, TypeError):
        raise UploadError(f"{current}/index.json cannot be read; nothing of {device} is changed") from None
    at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = False
    try:
        for route, file in pictures.items():
            bucket.copy(f"{current}/{route}", f"{previous}/{route}", route in index)
            bucket.put(f"{current}/{route}", file.read_bytes(), "image/png")
            index[route] = {"commit": commit, "at": at}
            written = True
        if whole and not issue:
            for route in [r for r in index if r not in pictures and safe_picture(r)]:
                bucket.copy(f"{current}/{route}", f"{previous}/{route}", True)
                bucket.call("DELETE", f"{current}/{route}", missing_ok=True)
                del index[route]
    finally:
        # Also after a broken run, the index says which pictures are new.
        # An index that could not be read is not replaced before a write has proven that the folder is ours.
        if written or not refused:
            document = {"project": project, "device": device, "pictures": dict(sorted(index.items()))}
            bucket.put(f"{current}/index.json", json.dumps(document, indent=1).encode(), "application/json")


def check(project: str, environ) -> None:
    """Write, read, copy and delete one small object of our own; UploadError says what is refused."""
    bucket, name, body = Bucket(environ), f"{project}/.check/{uuid.uuid4().hex}.txt", b"screenshots check"
    current, previous = f"{CURRENT}/{name}", f"{PREVIOUS}/{name}"
    bucket.put(current, body, "text/plain")
    try:
        if bucket.call("GET", current) != body:
            raise UploadError(f"GET {current}: not what was written")
        bucket.copy(current, previous, True)
        bucket.call("DELETE", previous)
    finally:
        bucket.call("DELETE", current)


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def project_name(given: str, options: str) -> str:
    try:
        named = given or str(json.loads(options or "{}").get("project") or "")
    except (ValueError, AttributeError):
        named = given
    name = named or re.split(r"[/:]", git("remote", "get-url", "origin").rstrip("/"))[-1].removesuffix(".git")
    if not NAME.fullmatch(name):
        raise UploadError("the project has no name that can be a folder; pass --project")
    return name


def issue_key(given: str, options: str) -> str:
    """The issue the pictures belong to; empty for those of the integration branch."""
    try:
        key = given or str(json.loads(options or "{}").get("screenshot_issue") or "")
    except (ValueError, AttributeError):
        raise UploadError("CI_OPTIONS_JSON cannot be read") from None
    if key and not ISSUE.fullmatch(key):
        raise UploadError("the issue has no key that can be a folder")
    return key


def upload(out: Path, project: str, commit: str, whole: bool, environ, issue: str = "") -> int:
    """Upload every device of ``out``; the number of pictures."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise UploadError("no commit: run this in the checkout the pictures were drawn from")
    devices = {}
    for folder in sorted(p for p in out.iterdir() if p.is_dir()):
        if folder.name not in DEVICES:
            raise UploadError(f"{folder.name} is not a device (NS-55.3)")
        if found := pictures_of(folder):
            devices[folder.name] = found
    if not devices:
        print("screenshots: no picture was drawn, nothing to upload")
        return 0
    bucket = Bucket(environ)
    for device, pictures in devices.items():
        upload_device(bucket, project, device, pictures, commit, whole, issue)
        print(f"screenshots: {len(pictures)} pictures uploaded to {folders(project, device, issue)[0]}/")
    return sum(map(len, devices.values()))


def main(argv: list[str] | None = None, environ=os.environ) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, nargs="?")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--whole", action="store_true")
    parser.add_argument("--project", default="")
    parser.add_argument("--commit", default="")
    parser.add_argument("--issue", default="")
    args = parser.parse_args(argv)
    if args.check == bool(args.out):
        parser.error("give OUT_DIR or --check")
    try:
        options = environ.get("CI_OPTIONS_JSON", "")
        if args.check:
            check(project_name(args.project, options), environ)
            print("screenshots: the bucket takes, gives, copies and deletes")
            return 0
        upload(args.out, project_name(args.project, options), args.commit or git("rev-parse", "HEAD"), args.whole, environ,
               issue_key(args.issue, options))
    except UploadError as error:
        print(f"screenshots upload failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
