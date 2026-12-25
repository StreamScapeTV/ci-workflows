"""A stand-in of the bucket's storage that obeys ETags: If-Match (404 for an object that is gone, else 412),
If-None-Match, HEAD with the object's metadata, copy and delete."""
from __future__ import annotations

import hashlib
import urllib.parse


def error(status: int, code: str) -> tuple:
    return status, {}, f"<Error><Code>{code}</Code><Message>secret detail</Message></Error>".encode()


class FakeStore:
    def __init__(self, objects: dict | None = None) -> None:
        self.objects, self.meta, self.requests = dict(objects or {}), {}, []
        self.refuse, self.no_list, self.broken, self.broken_folder = "", False, "", ""

    def etag(self, key: str) -> str:
        return f'"{hashlib.md5(self.objects[key]).hexdigest()}"'

    def handle(self, method: str, key: str, headers: dict, body: bytes) -> tuple:
        """(status, headers, body) of one request; ``headers`` with lower-case names."""
        self.requests.append((method, key))
        source = urllib.parse.unquote(headers.get("x-amz-copy-source", "")).removeprefix("/pictures/")
        if self.refuse:
            return error(404 if self.refuse == "NoSuchBucket" else 403, self.refuse)
        # A key that may not list is refused, not told "not found", for an object that is not there.
        wanted = source or (key if method in ("GET", "HEAD") else "")
        if self.no_list and wanted and wanted not in self.objects:
            return error(403, "AccessDenied")
        if method == "PUT":
            return self.put(key, source, headers, body)
        if method == "DELETE":
            self.objects.pop(key, None)
            return 204, {}, b""
        if key not in self.objects:
            return error(404, "NoSuchKey")
        sent = {"ETag": self.etag(key), **self.meta.get(key, {})}
        return 200, sent, b"" if method == "HEAD" else self.objects[key]

    def put(self, key: str, source: str, headers: dict, body: bytes) -> tuple:
        if self.broken_folder and key.startswith(self.broken_folder):
            return error(403, "AccessDenied")
        if self.broken and key.endswith(self.broken):
            return error(400, "IncompleteBody")
        if source:
            if source not in self.objects:
                return error(404, "NoSuchKey")
            if headers.get("x-amz-copy-source-if-match", self.etag(source)) != self.etag(source):
                return error(412, "PreconditionFailed")
            self.objects[key], self.meta[key] = self.objects[source], self.meta.get(source, {})
            return 200, {}, b"<CopyObjectResult/>"
        if wanted := headers.get("if-match"):
            if key not in self.objects:
                return error(404, "NoSuchKey")
            if wanted != self.etag(key):
                return error(412, "PreconditionFailed")
        if headers.get("if-none-match") == "*" and key in self.objects:
            return error(412, "PreconditionFailed")
        self.objects[key] = body
        self.meta[key] = {k: v for k, v in headers.items() if k.startswith("x-amz-meta-")}
        return 200, {"ETag": self.etag(key)}, b""
