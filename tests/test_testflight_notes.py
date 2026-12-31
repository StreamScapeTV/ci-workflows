"""scripts/ci/publish/testflight_notes.py fills What to Test of the uploaded build (a fake App Store Connect)."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/ci/publish"))
import testflight_notes as notes  # noqa: E402

BUNDLE = "com.example.app"


class Store:
    """The few answers of App Store Connect; it lists the build after `listed_after` questions."""

    def __init__(self, rows=(), listed_after=0, refuse=None, platform="IOS"):
        self.rows = {locale: text for locale, text in rows}
        self.listed_after, self.refuse, self.platform = listed_after, refuse, platform
        self.writes = []

    def request(self, method, url, jwt, body=None):
        parts = urlsplit(url)
        path, query = parts.path.removeprefix("/v1/"), {k: v[0] for k, v in parse_qs(parts.query).items()}
        if self.refuse:
            return self.refuse, b""
        if path == "apps":  # the filter of App Store Connect also returns longer ids
            return self.answer([{"id": "2", "attributes": {"bundleId": BUNDLE + ".beta", "primaryLocale": "fr-FR"}},
                                {"id": "1", "attributes": {"bundleId": BUNDLE, "primaryLocale": "en-US"}}])
        if path == "builds":
            self.listed_after -= 1
            asked = (query["filter[app]"], query["filter[version]"], query["filter[preReleaseVersion.version]"],
                     query["filter[preReleaseVersion.platform]"])
            known = asked == ("1", "45", "1.2.3", self.platform) and self.listed_after < 0
            return self.answer([{"id": "b"}] if known else [])
        if path == "builds/b/betaBuildLocalizations":
            return self.answer([{"id": locale, "attributes": {"locale": locale, "whatsNew": text}}
                                for locale, text in self.rows.items()])
        data = json.loads(body)["data"]
        self.writes.append(method)
        if method == "PATCH":
            self.rows[path.rsplit("/", 1)[1]] = data["attributes"]["whatsNew"]
            return self.answer({})
        assert data["relationships"]["build"]["data"]["id"] == "b"
        self.rows[data["attributes"]["locale"]] = data["attributes"]["whatsNew"]
        return self.answer({}, 201)

    @staticmethod
    def answer(data, status=200):
        return status, json.dumps({"data": data}).encode()


class TestflightNotes(unittest.TestCase):
    def fill(self, store, text="New", kind="ios", key=True):
        """The one line printed at the end; the step always passes."""
        with tempfile.TemporaryDirectory() as temporary, contextlib.chdir(temporary):
            archive = Path("out/Runner.xcarchive")
            archive.mkdir(parents=True)
            (archive / "Info.plist").write_bytes(plistlib.dumps({"ApplicationProperties": {
                "CFBundleIdentifier": BUNDLE, "CFBundleShortVersionString": "1.2.3", "CFBundleVersion": "45"}}))
            env = {"CI_OUT": "out", "CI_ALTOOL_TYPE": kind, "CI_OPTIONS_JSON": json.dumps({"stages": ["release"], "notes": text})}
            clock = iter(range(0, 10 ** 6, notes.POLL_SECONDS))
            token = mock.patch.object(notes.apple, "token", lambda folder: "jwt") if key else contextlib.nullcontext()
            printed = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(notes.apple, "request", store.request), token, \
                    mock.patch.object(notes.time, "sleep", lambda seconds: None), \
                    mock.patch.object(notes.time, "monotonic", lambda: next(clock)), contextlib.redirect_stdout(printed):
                for name in [n for n in os.environ if n.startswith("APP_STORE_CONNECT_")]:
                    del os.environ[name]
                self.assertEqual(notes.main(), 0)
            return printed.getvalue().splitlines()[-1]

    def test_the_notes_of_the_release_are_set_in_the_primary_language_only(self):
        for name, rows in (("an empty text", [("en-US", None), ("de-DE", "alt")]), ("an older text", [("en-US", "Old"), ("de-DE", "alt")]),
                           ("no text at all", [("de-DE", "alt")])):
            with self.subTest(name):
                store = Store(rows=rows)
                line = self.fill(store, "New\n- “one”\n")
                self.assertEqual(store.rows, {"en-US": "New\n- “one”", "de-DE": "alt"})
                self.assertIn("1.2.3 (45) is set and read back: en-US", line)

    def test_a_mac_build_is_found_as_one(self):
        store = Store(platform="MAC_OS")
        self.fill(store, kind="macos")
        self.assertEqual(store.rows, {"en-US": "New"})

    def test_it_waits_for_the_build_to_be_listed(self):
        store = Store(listed_after=5)
        self.fill(store)
        self.assertEqual(store.rows, {"en-US": "New"})

    def test_a_repeated_release_writes_nothing_new(self):
        store = Store(rows=[("en-US", "New")])
        line = self.fill(store, "New\n")
        self.assertEqual(store.writes, [])
        self.assertIn("is set and read back", line)

    def test_whatever_goes_wrong_is_a_warning_and_the_release_passes(self):
        cases = [("no text", Store(), None, True, "no release notes"),
                 ("blank text", Store(), " \n", True, "no release notes"),
                 ("too long", Store(), "x" * 4001, True, "4001 characters"),
                 ("never listed", Store(listed_after=10 ** 6), "New", True, "after 30 minutes"),
                 ("refused", Store(refuse=403), "New", True, "HTTP 403"),
                 ("Apple is down", Store(refuse=503), "New", True, "HTTP 503"),
                 ("no key", Store(), "New", False, "API key")]
        for name, store, text, key, reason in cases:
            with self.subTest(name):
                line = self.fill(store, text, key=key)
                self.assertTrue(line.startswith("WARNING: What to Test is not set"), line)
                self.assertIn(reason, line)
                self.assertEqual(store.rows, {})


if __name__ == "__main__":
    unittest.main()
