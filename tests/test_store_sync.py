"""The store connector (Agent State NS-56.23): Google Play against a stand-in of its API, the App Store against stand-ins of
Fastlane's objects (tests/store_app_store.rb)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci/store"))
import google_play  # noqa: E402
import sync  # noqa: E402

GOOGLE = {"client_email": "robot@example.invalid", "private_key": "made up"}


def row(field: str, value, language: str = "en-US", write: bool = True) -> dict:
    return {"field": field, "language": language, "value": value, "write": write}


class Google:
    """Holds listings, details and pictures; an edit works on a copy that only its commit puts in their place."""

    def __init__(self, refuse_commit: str = ""):
        self.live = {"listings": {"en-US": {"language": "en-US", "title": "Shop", "shortDescription": "Old", "video": "keep"}},
                     "details": {"defaultLanguage": "en-US", "contactWebsite": "https://example.invalid"}, "images": {}}
        self.refuse_commit, self.commits, self.edit = refuse_commit, [], None

    def __call__(self, method: str, url: str, body, headers: dict) -> dict:
        if url == google_play.TOKEN:
            return {"access_token": "t"}
        path = url.split("/edits", 1)[1]
        if method == "POST" and path == "":
            self.edit = json.loads(json.dumps(self.live))
            return {"id": "e1"}
        if ":commit" in path:
            self.commits.append(path.split("?", 1)[1])
            if self.refuse_commit:
                raise google_play.Refused(self.refuse_commit)
            self.live = self.edit
            return {}
        parts = path.split("?")[0].split("/")[2:]
        if not parts:
            return {}
        if parts == ["listings"]:
            return {"listings": list(self.edit["listings"].values())}
        if parts == ["details"]:
            if method == "PATCH":
                self.edit["details"].update(json.loads(body))
            return self.edit["details"]
        if len(parts) == 2:
            self.edit["listings"][parts[1]] = json.loads(body)
            return {}
        images = self.edit["images"].setdefault("/".join(parts[1:]), [])
        if method == "DELETE":
            images.clear()
        if method == "POST":
            images.append({"sha256": sync.hashlib.sha256(body).hexdigest()})
        return {"images": images}


class GooglePlayTests(unittest.TestCase):
    def run_rows(self, google: Google, rows: list, save: bool, review: bool = False) -> dict:
        with mock.patch.object(google_play, "assertion", return_value="a"):
            return google_play.GooglePlay("com.example.shop", GOOGLE, google).run(rows, save, review)

    def did(self, out: dict) -> list:
        return [one["did"] for one in out["rows"]]

    def test_a_run_without_saving_only_shows(self):
        google = Google()
        out = self.run_rows(google, [row("name", "Shop \r\n"), row("short_description", "New"), row("privacy_url", "https://x", ""),
                                     row("description", None), row("icon", "store/icon.png", "")], False)
        self.assertEqual(self.did(out), ["same", "would_change", "cannot", "read", "cannot"])
        self.assertEqual(out["rows"][1]["live"], "Old")
        self.assertEqual(google.commits, [])

    def test_what_may_be_saved_is_saved_and_read_back(self):
        google = Google()
        picture = Path(self.enterContext(sync.tempfile.TemporaryDirectory())) / "a.png"
        picture.write_bytes(b"picture")
        wanted = [{"file": "a.png", "sha256": sync.hashlib.sha256(b"picture").hexdigest(), "path": str(picture)}]
        out = self.run_rows(google, [row("short_description", "New"), row("name", "Other", write=False), row("description", "Text", "de-DE"),
                                     row("marketing_url", "https://example.invalid/shop", ""), row("screenshots_phone", wanted)], True)
        self.assertEqual(self.did(out), ["changed", "read", "changed", "changed", "changed"])
        self.assertEqual(google.live["listings"]["en-US"], {"language": "en-US", "title": "Shop", "shortDescription": "New", "video": "keep"})
        self.assertEqual(google.live["listings"]["de-DE"]["fullDescription"], "Text")
        self.assertEqual(google.commits, ["changesNotSentForReview=true&changesInReviewBehavior=ERROR_IF_IN_REVIEW"])

    def test_the_pictures_of_every_language_keep_their_order(self):
        google = Google()
        folder = Path(self.enterContext(sync.tempfile.TemporaryDirectory()))
        languages = [f"l{n}" for n in range(12)]
        google.live["listings"].update({name: {"language": name} for name in languages})
        rows = []
        for name in languages:
            for field in ("screenshots_phone", "screenshots_tablet_7"):
                wanted = []
                for n in range(4):
                    body = f"{name} {field} {n}".encode()
                    (folder / f"{name}-{field}-{n}").write_bytes(body)
                    wanted.append({"file": "a.png", "sha256": sync.hashlib.sha256(body).hexdigest(), "path": str(folder / f"{name}-{field}-{n}")})
                rows.append(row(field, wanted, name))
        out = self.run_rows(google, rows, True)
        self.assertEqual(set(self.did(out)), {"changed"})
        self.assertEqual(len(google.commits), 1)

    def test_a_refused_picture_saves_nothing(self):
        google = Google()
        google.live["listings"]["de-DE"] = {"language": "de-DE"}
        path = Path(self.enterContext(sync.tempfile.TemporaryDirectory())) / "a.png"
        path.write_bytes(b"picture")
        wanted = [{"file": "a.png", "sha256": sync.hashlib.sha256(b"picture").hexdigest(), "path": str(path)}]

        def refusing(method, url, body, headers):
            if method == "POST" and "/de-DE/" in url:
                raise google_play.Refused("Google Play answered 400: too large")
            return google(method, url, body, headers)

        out = self.run_rows(refusing, [row("screenshots_phone", wanted), row("screenshots_phone", wanted, "de-DE")], True)
        self.assertEqual(self.did(out), ["cannot", "cannot"])
        self.assertIn("too large. Nothing was saved.", out["note"])
        self.assertEqual((google.commits, google.live["images"]), ([], {}))

    def test_changes_go_for_review_only_when_asked(self):
        google = Google()
        self.assertEqual(self.did(self.run_rows(google, [row("short_description", "New")], True, True)), ["changed"])
        self.assertEqual(google.commits, ["changesInReviewBehavior=ERROR_IF_IN_REVIEW"])

    def test_a_refused_commit_saves_nothing_and_says_why(self):
        google = Google("Google Play answered 400: changes are sent for review automatically")
        out = self.run_rows(google, [row("short_description", "New")], True)
        self.assertEqual(self.did(out), ["cannot"])
        self.assertIn("sent for review automatically. Nothing was saved.", out["note"])
        self.assertEqual(google.live["listings"]["en-US"]["shortDescription"], "Old")
        self.assertEqual(len(google.commits), 1)


class SyncTests(unittest.TestCase):
    def test_a_key_that_is_missing_is_named_and_nothing_is_asked(self):
        done = subprocess.run([sys.executable, str(ROOT / "scripts/ci/store/sync.py"), "-"], capture_output=True, text=True, check=False,
                              input=json.dumps({"store": "google_play", "app": "a", "save": True, "rows": []}), env={"PATH": "/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", done.stderr)

    def test_a_picture_with_other_bytes_is_refused(self):
        folder = Path(self.enterContext(sync.tempfile.TemporaryDirectory()))
        (folder / "a.png").write_bytes(b"one")
        with self.assertRaises(sync.Stopped):
            sync.fetch([row("icon", [{"file": "a.png", "sha256": "0" * 64, "url": (folder / "a.png").as_uri()}])], folder)

    @unittest.skipUnless(shutil.which("ruby"), "no ruby")
    def test_the_app_store(self):
        done = subprocess.run(["ruby", str(ROOT / "tests/store_app_store.rb")], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
