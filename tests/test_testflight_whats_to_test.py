from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import testflight_whats_to_test as tf

CHANGELOG = "## Unreleased\n\n## 1.0.0 (80)\n\n### Added\n\n- Opens clusters\n"
NOTES = "Added\n• Opens clusters"


def archive(root: Path, name: str, platform: str, bundle="dev.example.app", version="1.0.0", build="80") -> None:
    path = root / name
    app = path / "Products/Applications/App.app"
    (app / ("Contents" if platform == "MacOSX" else "")).mkdir(parents=True)
    (path / "Info.plist").write_bytes(plistlib.dumps({"ApplicationProperties": {
        "ApplicationPath": "Applications/App.app", "CFBundleIdentifier": bundle,
        "CFBundleShortVersionString": version, "CFBundleVersion": build}}))
    inner = app / "Contents/Info.plist" if platform == "MacOSX" else app / "Info.plist"
    inner.write_bytes(plistlib.dumps({"CFBundleSupportedPlatforms": [platform]}))


class FakeAsc:
    """The App Store Connect boundary: records calls, answers like the API."""

    def __init__(self, states=("VALID",), localizations=None, apps=1, readback=True):
        self.calls, self.states, self.apps, self.readback = [], list(states), apps, readback
        self.localizations = localizations if localizations is not None else []

    def request(self, method, url, body):
        self.calls.append((method, url, json.loads(body) if body else None))
        if "/apps?" in url:
            return 200, json.dumps({"data": [{"id": f"app{i}"} for i in range(self.apps)]}).encode()
        if "/builds?" in url:
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return 200, json.dumps({"data": [{"id": "b1", "attributes": {"processingState": state}}]}).encode()
        if url.endswith("betaBuildLocalizations") and method == "POST":
            self.localizations.append({"id": "l1", "attributes": body_attrs(body)})
            return 201, b"{}"
        if "/betaBuildLocalizations/" in url and method == "PATCH":
            self.localizations[0]["attributes"]["whatsNew"] = json.loads(body)["data"]["attributes"]["whatsNew"]
            return 200, b"{}"
        if "betaBuildLocalizations" in url:
            data = self.localizations if self.readback or method != "GET" else []
            return 200, json.dumps({"data": data}).encode()
        raise AssertionError(url)


def body_attrs(body):
    return json.loads(body)["data"]["attributes"]


class WhatsToTestTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.temp, ignore_errors=True))
        self.changelog = self.temp / "CHANGELOG.md"
        self.changelog.write_text(CHANGELOG)
        self.work = self.temp / "work"
        self.work.mkdir()

    def apply(self, asc, version="1.0.0", build="80"):
        sleeps = []
        result = tf.apply(self.changelog, version, build, self.work, api=tf.Api("jwt", asc.request),
                          sleep=sleeps.append, clock=iter(range(0, 10**6, 30)).__next__)
        return result, sleeps

    def test_sets_the_notes_of_both_platforms_after_processing(self):
        archive(self.work, "App-ios.xcarchive", "iPhoneOS")
        archive(self.work, "App-macos.xcarchive", "MacOSX")
        asc = FakeAsc(states=("PROCESSING", "VALID"))
        out = io.StringIO()
        with redirect_stdout(out):
            _, sleeps = self.apply(asc)
        self.assertTrue(sleeps)  # waited while processing
        queries = [c[1] for c in asc.calls if "/builds?" in c[1]]
        self.assertTrue(any("preReleaseVersion.platform%5D=IOS" in q for q in queries))
        self.assertTrue(any("preReleaseVersion.platform%5D=MAC_OS" in q for q in queries))
        self.assertTrue(all("filter%5Bversion%5D=80" in q for q in queries))
        posts = [c for c in asc.calls if c[0] in ("POST", "PATCH")]
        self.assertTrue(posts)
        self.assertEqual(posts[0][2]["data"]["attributes"], {"locale": "en-US", "whatsNew": NOTES})
        self.assertIn("TESTFLIGHT_WHATS_TO_TEST=SET platform=IOS", out.getvalue())
        self.assertNotIn(NOTES, out.getvalue())

    def test_existing_localization_is_patched_and_only_whats_new_is_written(self):
        archive(self.work, "App.xcarchive", "iPhoneOS")
        asc = FakeAsc(localizations=[{"id": "l9", "attributes": {"locale": "en-US", "whatsNew": "old"}}])
        with redirect_stdout(io.StringIO()):
            self.apply(asc)
        patch_call = next(c for c in asc.calls if c[0] == "PATCH")
        self.assertTrue(patch_call[1].endswith("/betaBuildLocalizations/l9"))
        self.assertEqual(patch_call[2]["data"]["attributes"], {"whatsNew": NOTES})
        self.assertFalse([c for c in asc.calls if "betaAppReviewDetails" in c[1] or "betaAppLocalizations" in c[1]])

    def test_failures(self):
        archive(self.work, "App.xcarchive", "iPhoneOS")
        for asc, message in ((FakeAsc(states=("INVALID",)), "invalid"), (FakeAsc(apps=0), "exactly one"),
                             (FakeAsc(apps=2), "exactly one"), (FakeAsc(readback=False), "read back")):
            with self.assertRaisesRegex(tf.NotesError, message):
                self.apply(asc)

    def test_never_processed_times_out(self):
        archive(self.work, "App.xcarchive", "iPhoneOS")
        with self.assertRaisesRegex(tf.NotesError, "not processed in time"):
            self.apply(FakeAsc(states=("PROCESSING",)))

    def test_http_error_names_no_provider_text(self):
        archive(self.work, "App.xcarchive", "iPhoneOS")
        api = tf.Api("jwt", lambda m, u, b: (403, b"secret provider text"))
        with self.assertRaises(tf.NotesError) as caught:
            tf.apply(self.changelog, "1.0.0", "80", self.work, api=api)
        self.assertNotIn("secret", str(caught.exception))

    def test_archive_must_match_the_release_and_exist(self):
        with self.assertRaisesRegex(tf.NotesError, "no \\*.xcarchive"):
            self.apply(FakeAsc())
        archive(self.work, "App.xcarchive", "iPhoneOS", build="79")
        with self.assertRaisesRegex(tf.NotesError, "version and build"):
            self.apply(FakeAsc())

    def test_manual_build_without_version_uses_unreleased(self):
        self.changelog.write_text("## Unreleased\n\n### Added\n\n- Try this\n")
        archive(self.work, "App.xcarchive", "iPhoneOS")
        asc = FakeAsc()
        with redirect_stdout(io.StringIO()):
            self.apply(asc, version="", build="80")
        self.assertEqual([c for c in asc.calls if c[0] == "POST"][0][2]["data"]["attributes"]["whatsNew"], "Added\n• Try this")

    def run_main(self, phase, env):
        out, err = io.StringIO(), io.StringIO()
        base = {"CI_APPLE_TESTFLIGHT_RELEASE_VERSION": "1.0.0", "CI_APPLE_TESTFLIGHT_BUILD_NUMBER": "80"}
        with patch.dict(os.environ, {**base, **env}), redirect_stdout(out), redirect_stderr(err):
            code = tf.main([phase, "--changelog", str(self.changelog)])
        return code, out.getvalue(), err.getvalue()

    def test_validate_is_ready_or_fails_before_any_upload(self):
        self.assertEqual(self.run_main("validate", {})[:2], (0, "TESTFLIGHT_WHATS_TO_TEST=READY characters=%d\n" % len(NOTES)))
        self.changelog.write_text("## Unreleased\n\n## 1.0.0 (79)\n\n### Added\n\n- A\n")
        code, _, err = self.run_main("validate", {})
        self.assertEqual(code, 1)
        self.assertIn("no section '## 1.0.0 (80)'", err)
        self.changelog.unlink()
        self.assertEqual(self.run_main("validate", {})[0], 1)

    def test_opt_out_and_bad_option(self):
        self.changelog.unlink()
        code, out, _ = self.run_main("validate", {"CI_REQUEST_OPTIONS": '{"testflight_notes":"skip"}'})
        self.assertEqual(code, 0)
        self.assertIn("SKIPPED", out)
        self.assertEqual(self.run_main("validate", {"CI_REQUEST_OPTIONS": '{"testflight_notes":"maybe"}'})[0], 1)
        self.assertEqual(self.run_main("validate", {"CI_REQUEST_OPTIONS": '{"runner_label":"x"}'})[0], 1)  # required by default

    def test_workflow_validates_before_the_lane_and_applies_before_the_key_is_removed(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/apple.yml").read_text())
        steps = next(job for job in workflow["jobs"].values()
                     if any(s.get("name") == "Run fixed Apple lane" for s in job.get("steps", [])))["steps"]
        names = [s.get("name") for s in steps]
        by = {s.get("name"): s for s in steps}
        order = ["Prepare fixed TestFlight release context", "Validate TestFlight What to Test notes", "Run fixed Apple lane",
                 "Set TestFlight What to Test", "Revoke this run's throwaway Apple development certificates",
                 "Clean TestFlight credential and release state", "Report TestFlight What to Test failure"]
        self.assertEqual([names.index(n) for n in order], sorted(names.index(n) for n in order))
        apply = by["Set TestFlight What to Test"]
        self.assertTrue(apply["continue-on-error"])  # the build-number bump still runs; the report step turns the run red
        self.assertIn("steps.commands.outcome == 'success'", apply["if"])
        self.assertEqual(set(apply["env"]), {"CI_REQUEST_OPTIONS", "CI_APPLE_TESTFLIGHT_KEY_ID", "CI_APPLE_TESTFLIGHT_ISSUER_ID"})
        self.assertIn("failure", by["Report TestFlight What to Test failure"]["if"])
        self.assertIn("exit 1", by["Report TestFlight What to Test failure"]["run"])
        self.assertNotIn("continue-on-error", by["Validate TestFlight What to Test notes"])


if __name__ == "__main__":
    unittest.main()
