"""Google Play, the exact retry and Google's refusals (Agent State NS-50.15): play.sh against a stub curl."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/publish/play.sh"
CURL = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
url = next(a for a in reversed(args) if a.startswith("https://"))
method = args[args.index("-X") + 1] if "-X" in args else "POST" if "-d" in args else "GET"
path, _, query = url.rsplit("/", 1)[-1].partition("?")
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(f"{method} {path}{'?' + query if path.endswith(':commit') else ''}\n")
answers = {"token": {"access_token": "t"}, "edits": {"id": "e"}, "tracks": {"tracks": json.loads(os.environ["TRACKS"])},
           "bundles": {"bundles": json.loads(os.environ["BUNDLES"])}}
status, body = 200, answers.get(path, {})
if method == "POST" and path == "bundles":
    body = {"versionCode": 42}
refused = os.environ.get("REFUSE", "")
if refused and path == refused.split("=")[0]:
    status, body = 400, {"error": {"message": refused.split("=", 1)[1], "details": [{"reason": os.environ.get("REASON", "")}]}}
open(args[args.index("-o") + 1], "w").write(json.dumps(body))
sys.stdout.write(str(status))
"""

COMMIT = "POST e:commit?changesInReviewBehavior=ERROR_IF_IN_REVIEW"


def release(track: str, status: str, code: str = "42") -> dict:
    return {"track": track, "releases": [{"status": status, "versionCodes": [code]}]}


@unittest.skipUnless(shutil.which("jq") and shutil.which("openssl"), "jq or openssl is not installed")
class PlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        key = subprocess.run(["openssl", "genrsa", "2048"], capture_output=True, text=True, check=True).stdout
        account = json.dumps({"private_key": key, "client_email": "a@example.org"})
        cls.account = base64.b64encode(account.encode()).decode()

    def play(self, *args: str, tracks: list = (), bundles: list = (), **env: str):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "bin").mkdir()
        (root / "bin/curl").write_text(CURL)
        (root / "bin/curl").chmod(0o755)
        (root / "out/dist").mkdir(parents=True)
        (root / "out/dist/app.aab").write_text("aab")
        environment = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}", "STUB_LOG": str(root / "log"),
                       "CI_OUT": str(root / "out"), "CI_VERSION": "1.4.0", "CI_BUILD_NUMBER": "42", "CI_PACKAGE_NAME": "a.b",
                       "CI_PLAY_TRACK": "", "CI_OPTIONS_JSON": "", "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64": self.account,
                       "TRACKS": json.dumps(list(tracks)), "BUNDLES": json.dumps(list(bundles)), **env}
        result = subprocess.run(["bash", str(SCRIPT), *args], cwd=root, env=environment, capture_output=True, text=True,
                                timeout=60)
        return result, (root / "log").read_text().splitlines()

    def test_a_new_version_code_is_uploaded_as_a_completed_release(self):
        result, log = self.play()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uploaded version code 42 to internal", result.stdout)
        self.assertEqual(log[-3:], ["POST bundles", "PUT internal", COMMIT])

    def test_a_build_with_another_version_code_is_put_on_no_track(self):
        result, log = self.play(CI_BUILD_NUMBER="43")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("took version code 42, asked for was 43", result.stderr)
        self.assertEqual(log[-1], "POST bundles")

    def test_the_exact_repeat_passes_without_an_upload(self):
        for args, code in (((), 0), (("--check",), 10)):
            result, log = self.play(*args, tracks=[release("internal", "completed"), release("beta", "completed")])
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertIn("already released", result.stdout)
            self.assertFalse([line for line in log if line.startswith(("PUT", "POST bundles", "POST e:commit"))], log)

    def test_the_code_anywhere_else_is_refused_with_the_place(self):
        cases = [({"tracks": [release("beta", "completed")]}, "beta completed"),
                 ({"tracks": [release("internal", "draft")]}, "internal draft"),
                 ({"bundles": [{"versionCode": 42}]}, "an uploaded bundle only")]
        for state, place in cases:
            for args in ((), ("--check",)):
                with self.subTest(place=place, args=args):
                    result, log = self.play(*args, **state)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(place, result.stderr)
                    self.assertFalse([line for line in log if line.startswith(("PUT", "POST bundles"))])

    def test_the_check_of_a_free_code_uploads_nothing(self):
        result, log = self.play("--check", tracks=[release("internal", "completed", "41")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log, ["POST token", "POST edits", "GET tracks", "GET bundles"])

    def test_a_higher_code_on_the_track_replaces_this_build(self):
        several = {"track": "internal", "releases": [{"status": "completed", "versionCodes": ["41"]},
                                                     {"status": "inProgress", "versionCodes": ["9", "100"]},
                                                     {"status": "draft", "versionCodes": ["101"]}]}
        cases = [([release("internal", "completed", "43")], {}, "43"), ([release("internal", "inProgress", "43")], {}, "43"),
                 ([several], {}, "100"), ([release("beta", "completed", "43")], {"CI_PLAY_TRACK": "beta"}, "43")]
        for tracks, env, newer in cases:
            for args, code in (((), 0), (("--check",), 10)):
                with self.subTest(tracks=tracks, args=args):
                    result, log = self.play(*args, tracks=tracks, bundles=[{"versionCode": 42}], **env)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertIn(f"replaced by {newer}", result.stdout)
                    self.assertEqual(log, ["POST token", "POST edits", "GET tracks"])

    def test_a_lower_code_a_higher_draft_or_a_higher_one_elsewhere_uploads(self):
        for tracks in ([release("internal", "completed", "9")], [release("beta", "completed", "43")],
                       [release("internal", "draft", "43")], [{"track": "internal"}]):
            with self.subTest(tracks=tracks):
                result, log = self.play(tracks=tracks)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log[-3:], ["POST bundles", "PUT internal", COMMIT])

    def test_a_first_release_prints_googles_message_and_makes_no_draft(self):
        message = "Only releases with status draft may be created on draft app."
        result, log = self.play(REFUSE=f"e:commit={message}")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"Google Play answered 400: {message}", result.stderr)
        self.assertIn("first rollout once in Play Console", result.stderr)
        self.assertEqual(log.count("PUT internal"), 1, "no second try as a draft")

    def test_a_running_review_is_not_cancelled(self):
        result, log = self.play(REFUSE="e:commit=You already have changes in review.", REASON="CHANGES_ALREADY_IN_REVIEW")
        self.assertEqual(result.returncode, 1)
        self.assertIn("was not cancelled", result.stderr)
        self.assertEqual([line for line in log if ":commit" in line], [COMMIT], "no second try that cancels it")


if __name__ == "__main__":
    unittest.main()
