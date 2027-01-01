"""The bucket of the pictures (Agent State NS-55.5 and 55.14): signed S3 calls, path style, below the two screenshot folders and ``store/`` only.

Nothing here prints or raises an address, a bucket name or a key.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import http.client
import re
import threading
import time
import urllib.parse

CURRENT, PREVIOUS = "screenshots", "screenshots-previous"
STORE = "store"  # the pictures of store information (Agent State NS-56.6)
TRIES = 3
# The object's own checksum, kept as user metadata: it says without a download whose bytes an object holds.
SHA_HEADER = "x-amz-meta-sha256"


class UploadError(Exception):
    """A message that holds no address, no bucket name and no key."""

    def __init__(self, message: str, denied: bool = False, status: int = 0) -> None:
        super().__init__(message)
        self.status = status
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
    """Read, head, copy, delete and write; the writes of the pictures and their index with a condition. Each thread
    keeps its connection: a new one for every request cost most of an upload."""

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
        self.local = threading.local()

    def path(self, key: str) -> str:
        if not key.startswith((f"{CURRENT}/", f"{PREVIOUS}/", f"{STORE}/")) or ".." in key.split("/") or "" in key.split("/"):
            raise UploadError("refused a key outside the screenshot folders")
        return urllib.parse.quote(f"{self.base}/{self.name}/{key}", safe="/-_.~")

    def send(self, method: str, path: str, body: bytes, headers: dict) -> tuple[int, dict, bytes]:
        """One request: status (0: no answer), headers with lower-case names, body."""
        connection = getattr(self.local, "connection", None)
        if connection is None:
            kind = http.client.HTTPSConnection if self.secure else http.client.HTTPConnection
            connection = self.local.connection = kind(self.host, timeout=60)
        try:
            connection.request(method, path, body=body or None, headers={**headers, "Content-Length": str(len(body))})
            reply = connection.getresponse()
            return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
        except (OSError, http.client.HTTPException) as error:
            connection.close()  # the next request opens a new one
            return 0, {}, type(error).__name__.encode()

    def signed(self, method: str, key: str, body: bytes = b"", extra: dict | None = None) -> tuple[int, dict, bytes]:
        path, body_hash = self.path(key), hashlib.sha256(body).hexdigest()
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        headers = {"host": self.host, "x-amz-content-sha256": body_hash, "x-amz-date": now, **(extra or {})}
        headers["Authorization"] = sign(method, path, headers, body_hash, self.region, self.key_id, self.secret)
        return self.send(method, path, body, headers)

    def error(self, operation: str, key: str, status: int, data: bytes) -> UploadError:
        code = re.search(rb"<Code>([A-Za-z0-9]+)</Code>", data)
        why = code.group(1).decode() if code else data.decode(errors="replace") if status == 0 else ""
        # A HEAD reply has no body: its 403 is the refusal of a missing object too.
        denied = status == 403 and (why == "AccessDenied" or operation == "HEAD")
        return UploadError(f"{operation} {key}: {status or 'no answer'} {why}".rstrip(), denied=denied, status=status)

    def request(self, method: str, key: str, body: bytes = b"", extra: dict | None = None, missing_ok: bool = False):
        """(headers, body) of the reply, tried again after a lost answer or a 5xx; None when missing and ``missing_ok``.
        Not for a write that has a condition: that one is not repeated blindly (``write``)."""
        operation = "COPY" if "x-amz-copy-source" in (extra or {}) else method
        for attempt in range(1, TRIES + 1):
            status, headers, data = self.signed(method, key, body, extra)
            # A copy can answer 200 and hold an error.
            if 0 < status < 300 and not (operation == "COPY" and b"<Error>" in data):
                return headers, data
            if status == 404 and missing_ok and b"NoSuchBucket" not in data:
                return None
            if attempt == TRIES or 300 <= status < 500:
                raise self.error(operation, key, status, data)
            time.sleep(attempt)

    def call(self, method: str, key: str, body: bytes = b"", extra: dict | None = None, missing_ok: bool = False):
        reply = self.request(method, key, body, extra, missing_ok)
        return None if reply is None else reply[1]

    def head(self, key: str, known: bool) -> dict | None:
        """The headers of an object, None when it is not there. ``known``: the index names it, so a refusal is real."""
        try:
            reply = self.request("HEAD", key, missing_ok=True)
        except UploadError as error:
            if known or not error.denied:
                raise
            return None
        return None if reply is None else reply[0]

    def copy(self, source: str, target: str, known: bool, etag: str | None = None) -> bool:
        """Keep ``source`` at ``target``; a source that is not there is nothing to keep. ``known``: the index names the
        source. A refusal of one it does not name is that of a missing object; a write that is refused fails anyway.
        With ``etag`` only the object that still has it is copied; False when it has another now."""
        headers = {"x-amz-copy-source": self.path(source)[len(self.base):]}
        if etag:
            headers["x-amz-copy-source-if-match"] = etag
        try:
            self.call("PUT", target, extra=headers, missing_ok=True)
        except UploadError as error:
            if etag and error.status == 412:
                return False
            if known or not error.denied:
                raise
        return True

    @staticmethod
    def body_headers(body: bytes, kind: str) -> dict:
        return {"content-md5": base64.b64encode(hashlib.md5(body).digest()).decode(), "content-type": kind}

    def put(self, key: str, body: bytes, kind: str) -> None:
        self.request("PUT", key, body, self.body_headers(body, kind))

    def write(self, key: str, body: bytes, kind: str, etag: str | None, meta: dict | None = None) -> str:
        """One write only if the object still has ``etag`` (None: only if there is none). "written"; "changed" when it
        does not (412, 404 for an object that is gone, 409 for two writes at once); "unknown" after a lost answer or a
        5xx, when the object has to be read before anything is repeated."""
        condition = {"if-match": etag} if etag else {"if-none-match": "*"}
        status, _, data = self.signed("PUT", key, body, {**self.body_headers(body, kind), **condition, **(meta or {})})
        if 0 < status < 300:
            return "written"
        if status in (409, 412) or (status == 404 and b"NoSuchBucket" not in data):
            return "changed"
        if status == 0 or status >= 500:
            return "unknown"
        raise self.error("PUT", key, status, data)

    def delete(self, key: str) -> str:
        """One delete: "written", or "unknown" after a lost answer or a 5xx."""
        status, _, data = self.signed("DELETE", key)
        if 0 < status < 300 or (status == 404 and b"NoSuchBucket" not in data):
            return "written"
        if status == 0 or status >= 500:
            return "unknown"
        raise self.error("DELETE", key, status, data)
