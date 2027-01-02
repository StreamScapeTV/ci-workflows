"""The rows of Google Play, read and saved through Google's publishing API (Agent State NS-56.23).

Everything is saved in one edit: Google takes all of it or nothing. The edit is committed so that Google refuses it when a
review is running, and when it would send the changes for review by itself; then nothing is saved. Only with ``review``, which
the owner allows, they are sent for review; publishing them stays the owner's step while managed publishing is on.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

API = "https://androidpublisher.googleapis.com"
TOKEN = "https://oauth2.googleapis.com/token"
TEXTS = {"name": "title", "short_description": "shortDescription", "description": "fullDescription"}
PICTURES = {"icon": "icon", "feature_graphic": "featureGraphic", "screenshots_phone": "phoneScreenshots",
            "screenshots_tablet_7": "sevenInchScreenshots", "screenshots_tablet_10": "tenInchScreenshots"}
COMMIT = "changesInReviewBehavior=ERROR_IF_IN_REVIEW"
DRAFT = f"changesNotSentForReview=true&{COMMIT}"
NO_PICTURES = "Agent State holds a text and no pictures for it: upload them with work store picture."
AT_ONCE = 8  # languages whose pictures are uploaded at the same time
BY_HAND = "Google has no way for a program: an agent in the browser, or the owner."


class Refused(Exception):
    """What Google answered, in its own words."""


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def assertion(account: dict) -> str:
    now = int(time.time())
    claims = {"iss": account["client_email"], "scope": "https://www.googleapis.com/auth/androidpublisher", "aud": TOKEN,
              "iat": now, "exp": now + 600}
    unsigned = b64(b'{"alg":"RS256","typ":"JWT"}') + "." + b64(json.dumps(claims).encode())
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "key.pem")
        with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="utf-8") as file:
            file.write(account["private_key"])
        signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", path], input=unsigned.encode(), capture_output=True, check=True)
    return f"{unsigned}.{b64(signed.stdout)}"


def send(method: str, url: str, body: bytes | None, headers: dict) -> dict:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=120) as answer:
            return json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            said = json.loads(error.read())["error"]
            message = said if isinstance(said, str) else said.get("message", "")
        except (ValueError, KeyError):
            message = ""
        raise Refused(f"Google Play answered {error.code}: {message or 'no message'}") from None
    except (urllib.error.URLError, TimeoutError):
        raise Refused("Google Play could not be reached") from None


class GooglePlay:
    def __init__(self, package: str, account: dict, sender=send):
        self.sender = sender
        form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion(account)}
        self.token = sender("POST", TOKEN, urllib.parse.urlencode(form).encode(), {})["access_token"]
        self.app = f"/androidpublisher/v3/applications/{urllib.parse.quote(package)}/edits"

    def call(self, method: str, path: str, body=None, kind: str = "application/json", base: str = "") -> dict:
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        return self.sender(method, f"{API}{base}{self.app}{path}", data, {"Authorization": f"Bearer {self.token}", "Content-Type": kind})

    def run(self, rows: list, save: bool, review: bool = False) -> dict:
        seen = self.read(rows)
        todo = [row for row, one in zip(rows, seen) if one["did"] == "would_change"]
        if not save or not todo:
            return {"rows": seen, "note": None}
        why = None
        try:
            self.save(todo, review)
        except Refused as error:
            why = f"{error}. Nothing was saved."
        # what Google holds now says whether it was saved, also when its answer was lost
        try:
            now = self.read(rows)
        except Refused as error:
            raise Refused(f"{error}, so it is not known whether the changes were saved: read the store again") from None
        for one, after in zip(seen, now):
            if one["did"] == "would_change":
                one.pop("live", None)
                one.update({"did": "changed"} if after["did"] == "same" else
                           {**after, "did": "cannot", "why": why or "Google Play has another value after it was saved."})
        return {"rows": seen, "note": why}

    def read(self, rows: list) -> list:
        edit = f"/{self.call('POST', '', {})['id']}"
        try:
            held = {x["language"]: x for x in self.call("GET", f"{edit}/listings").get("listings", [])}
            details = self.call("GET", f"{edit}/details")
            return [self.look(edit, row, held, details) for row in rows]
        finally:
            self.call("DELETE", edit)

    def look(self, edit: str, row: dict, held: dict, details: dict) -> dict:
        field, want = row["field"], row["value"]
        about = {"field": field, "language": row["language"]}
        if field in TEXTS:
            now = held.get(row["language"], {}).get(TEXTS[field])
        elif field == "marketing_url":
            now = details.get("contactWebsite")
        elif field in PICTURES and isinstance(want, str):
            return {**about, "did": "cannot", "why": NO_PICTURES}
        elif field in PICTURES:
            language = row["language"] or details.get("defaultLanguage", "")
            images = self.call("GET", self.pictures(edit, language, field)).get("images", []) if language in held else []
            now = [image["sha256"] for image in images]
        else:
            return {**about, "did": "cannot", "why": BY_HAND}
        same = want is not None and (now == [p["sha256"] for p in want] if field in PICTURES else plain(now) == plain(want))
        live = (f"{len(now)} pictures, not the wanted ones" if now else None) if field in PICTURES else now
        one = {**about, "did": "same" if same else "would_change" if row["write"] and want is not None else "read"}
        return one if same or not live else {**one, "live": live}

    @staticmethod
    def pictures(edit: str, language: str, field: str) -> str:
        return f"{edit}/listings/{urllib.parse.quote(language)}/{PICTURES[field]}"

    def save(self, rows: list, review: bool) -> None:
        edit = f"/{self.call('POST', '', {})['id']}"
        try:
            self.fill(edit, rows)
            self.call("POST", f"{edit}:commit?{COMMIT if review else DRAFT}")
        except Refused:
            try:
                self.call("DELETE", edit)
            except Refused:
                pass  # Google drops an edit that is not committed by itself
            raise

    def fill(self, edit: str, rows: list) -> None:
        held = {x["language"]: x for x in self.call("GET", f"{edit}/listings").get("listings", [])}
        details = self.call("GET", f"{edit}/details")
        changed = {}
        for row in rows:
            if row["field"] in TEXTS:
                listing = changed.setdefault(row["language"], dict(held.get(row["language"], {"language": row["language"]})))
                listing[TEXTS[row["field"]]] = row["value"]
            elif row["field"] == "marketing_url":
                self.call("PATCH", f"{edit}/details", {"contactWebsite": row["value"]})
        for language, listing in changed.items():
            self.call("PUT", f"{edit}/listings/{urllib.parse.quote(language)}", listing)
        languages = {}
        for row in rows:
            if row["field"] in PICTURES:
                languages.setdefault(row["language"] or details["defaultLanguage"], []).append(row)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(lambda language: self.upload(edit, language, languages[language]), languages))

    def upload(self, edit: str, language: str, rows: list) -> None:
        """The pictures of one language, one after another: Google keeps the order they arrive in."""
        for row in rows:
            place = self.pictures(edit, language, row["field"])
            self.call("DELETE", place)
            for picture in row["value"]:
                with open(picture["path"], "rb") as file:
                    self.call("POST", f"{place}?uploadType=media", file.read(), "image/png", "/upload")


def plain(text: str | None) -> str:
    """As Agent State compares two texts: without line ends of Windows and without spaces at the ends of the lines."""
    return "\n".join(line.rstrip(" \t") for line in (text or "").replace("\r", "").split("\n")).strip()


def run(asked: dict, environ) -> dict:
    account = json.loads(base64.b64decode("".join(environ["GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64"].split())))
    return GooglePlay(asked["app"], account).run(asked["rows"], asked["save"], asked.get("review", False))
