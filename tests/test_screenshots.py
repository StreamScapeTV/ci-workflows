"""The screenshots stage (Agent State NS-55): the shared script and the upload, against a local stand-in of the bucket."""
from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("screenshots_upload", ROOT / "scripts/ci/screenshots_upload.py")
upload = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = upload  # its dataclass looks itself up there
spec.loader.exec_module(upload)
sys.path.insert(0, str(ROOT / "tests"))
from screenshots_fake import FakeStore  # noqa: E402

KEY_ID, SECRET = "stand-in-key-id", "stand-in-secret-value"
COMMIT, LATER = "a" * 40, "b" * 40
TIMES = {COMMIT: "2026-12-01T00:00:00Z", LATER: "2026-12-02T00:00:00Z"}
BACKUP = "backups/agent-state/2026-12-24.dump"


class StandIn(BaseHTTPRequestHandler):
    """Objects in memory; a request whose signature does not fit the key is refused."""

    protocol_version = "HTTP/1.1"  # a connection stays open, as with the bucket

    def setup(self):
        super().setup()
        self.server.connections += 1

    def log_message(self, *args):
        pass

    def reply(self, status: int, body: bytes = b"", headers: dict | None = None):
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_call(self):
        store = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        headers = {n: self.headers[n] for n in self.headers["Authorization"].split("SignedHeaders=")[1].split(",")[0].split(";")}
        expected = upload.sign(self.command, self.path, headers, hashlib.sha256(body).hexdigest(), "us-east-1", KEY_ID, SECRET)
        if expected != self.headers["Authorization"]:
            return self.reply(403, b"<Error><Code>SignatureDoesNotMatch</Code></Error>")
        key = urllib.parse.unquote(self.path).removeprefix("/pictures/")
        with store.lock:
            status, sent, data = store.fake.handle(self.command, key, {k.lower(): v for k, v in headers.items()}, body)
        self.reply(status, data, sent)

    do_GET = do_PUT = do_DELETE = do_HEAD = handle_call


class StandInTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        self.server.fake, self.server.lock = FakeStore({BACKUP: b"the backup"}), threading.Lock()
        self.server.connections = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.env = {"S3_ENDPOINT": f"http://127.0.0.1:{self.server.server_port}", "S3_BUCKET": "pictures",
                    "S3_REGION": "", "S3_GITHUB_TRANSPORT_ACCESS_KEY": KEY_ID, "S3_GITHUB_TRANSPORT_SECRET_KEY": SECRET}

    def out(self, pictures: dict) -> Path:
        out = Path(tempfile.mkdtemp(dir=self.work))
        for name, content in pictures.items():
            path = out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        return out

    def checkout(self, script: str | None) -> Path:
        source = Path(tempfile.mkdtemp(dir=self.work))
        git = ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run([*git, "remote", "add", "origin", "https://example.invalid/owner/example.git"], check=True)
        if script:
            (source / "tools").mkdir()
            (source / "tools/screenshots.sh").write_text(script)
            (source / "tools/screenshots.sh").chmod(0o755)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
        return source

    def stage(self, source: Path, kind="flutter", **env):
        self.ci_out = Path(tempfile.mkdtemp(dir=self.work))
        self.report = self.ci_out / "report.log"
        environment = {**os.environ, **self.env, "CI_OUT": str(self.ci_out), "CI_REPORT_FILE": str(self.report),
                       "CI_PRODUCT_TARGET": "", "CI_TEST_SELECTORS": "", "CI_OPTIONS_JSON": "{}", **env}
        return subprocess.run(["bash", str(ROOT / "scripts/ci" / kind / "screenshots.sh")], cwd=source, env=environment,
                              capture_output=True, text=True, timeout=60)

    def run_upload(self, pictures: dict, commit=COMMIT, whole=True):
        return upload.upload(self.out(pictures), "example", commit, whole, self.env, committed_at=TIMES[commit])

    def objects(self, folder: str) -> dict:
        prefix = f"{folder}/example/iphone/"
        return {k.removeprefix(prefix): v for k, v in self.server.fake.objects.items() if k.startswith(prefix)}

    def index(self) -> dict:
        return json.loads(self.objects("screenshots")["index.json"])["pictures"]


class UploadTests(StandInTest):
    def test_first_second_and_third_run_keep_the_newest_and_the_one_before(self):
        route = "iphone/accounts/[id]@dark.png"
        for number, commit in ((1, COMMIT), (2, LATER), (3, LATER)):
            self.run_upload({route: f"run {number}".encode()}, commit)
        self.assertEqual(self.objects("screenshots")["accounts/[id]/accounts_[id]__page__dark.png"], b"run 3")
        self.assertEqual(self.objects("screenshots-previous"), {"accounts/[id]/accounts_[id]__page__dark.png": b"run 2"})
        entry = self.index()["accounts/[id]/accounts_[id]__page__dark.png"]
        self.assertEqual(entry["commit"], LATER)
        datetime.datetime.strptime(entry["at"], "%Y-%m-%dT%H:%M:%SZ")
        document = json.loads(self.objects("screenshots")["index.json"])
        self.assertEqual((document["project"], document["device"]), ("example", "iphone"))

    def test_many_pictures_share_a_few_connections(self):
        self.run_upload({f"iphone/page{number}.png": str(number).encode() for number in range(40)})
        self.assertGreater(len(self.server.fake.requests), 150)
        self.assertLess(self.server.connections, 20)

    def test_a_whole_run_moves_a_removed_screen_and_a_run_of_one_route_does_not(self):
        self.run_upload({"iphone/settings.png": b"s", "iphone/settings/about.png": b"a"})
        self.run_upload({"iphone/settings.png": b"s2"}, LATER, whole=False)
        self.assertEqual(sorted(self.index()), ["settings/about/settings_about__page.png", "settings/settings__page.png"])
        self.assertEqual(self.index()["settings/about/settings_about__page.png"]["commit"], COMMIT)
        self.run_upload({"iphone/settings.png": b"s3"}, LATER)
        self.assertEqual(sorted(self.index()), ["settings/settings__page.png"])
        self.assertNotIn("settings/about/settings_about__page.png", self.objects("screenshots"))
        self.assertEqual(self.objects("screenshots-previous")["settings/about/settings_about__page.png"], b"a")

    def test_the_pictures_of_an_issue_never_replace_those_of_the_integration_branch(self):
        self.run_upload({"iphone/accounts.png": b"main"})
        shot = "iphone/accounts@412-menu_open.png"
        self.assertTrue(upload.names.is_picture("accounts@dark@412-menu-open.png"))
        for content in (b"one", b"two"):
            upload.upload(self.out({shot: content}), "example", LATER, True, self.env, "EX#7", TIMES[LATER])
        folder = "screenshots/example/issues/EX#7/iphone"
        self.assertEqual(self.server.fake.objects[f"{folder}/accounts/accounts__menu_open__step-412.png"], b"two")
        self.assertEqual(self.server.fake.objects[f"{folder}/previous/accounts/accounts__menu_open__step-412.png"], b"one")
        self.assertEqual(list(json.loads(self.server.fake.objects[f"{folder}/index.json"])["pictures"]),
                         ["accounts/accounts__menu_open__step-412.png"])
        self.assertEqual(self.objects("screenshots")["accounts/accounts__page.png"], b"main")
        self.assertEqual(list(self.index()), ["accounts/accounts__page.png"])
        for key in ("../x", "a/b"):
            with self.subTest(key=key), self.assertRaises(upload.UploadError):
                upload.issue_key(key, "")

    def test_nothing_outside_the_two_folders_is_touched_or_listed(self):
        self.server.fake.objects["screenshots/example/iphone/index.json"] = json.dumps(
            {"pictures": {"../../../" + BACKUP: {}, "/etc.png": {}}}).encode()
        self.run_upload({"iphone/index.png": b"x"})
        self.run_upload({"iphone/index.png": b"y"})
        self.assertEqual(self.server.fake.objects[BACKUP], b"the backup")
        for method, key in self.server.fake.requests:
            self.assertTrue(key.startswith(("screenshots/", "screenshots-previous/")), (method, key))
            self.assertNotIn("..", key)
        with self.assertRaises(upload.UploadError):
            upload.Bucket(self.env).call("DELETE", BACKUP)

    def test_an_upload_that_breaks_off_keeps_the_old_picture_and_says_which_are_new(self):
        self.run_upload({"iphone/a.png": b"a", "iphone/b.png": b"b"})
        self.server.fake.broken = "screenshots/example/iphone/b/b__page.png"
        with self.assertRaises(upload.UploadError) as raised:
            self.run_upload({"iphone/a.png": b"a2", "iphone/b.png": b"b2"}, LATER)
        self.assertEqual(self.objects("screenshots")["b/b__page.png"], b"b")
        self.assertEqual({k: v["commit"] for k, v in self.index().items()}, {"a/a__page.png": LATER, "b/b__page.png": COMMIT})
        self.assertIn("IncompleteBody", str(raised.exception))
        self.assertNotIn("secret", str(raised.exception))

    def test_a_key_that_may_not_list_uploads_the_first_and_the_second_time(self):
        self.server.fake.no_list = True
        self.run_upload({"iphone/a.png": b"a"})
        self.run_upload({"iphone/a.png": b"a2", "iphone/b.png": b"b"}, LATER)
        self.assertEqual(self.objects("screenshots")["a/a__page.png"], b"a2")
        self.assertEqual(self.objects("screenshots-previous"), {"a/a__page.png": b"a"})
        self.assertEqual(sorted(self.index()), ["a/a__page.png", "b/b__page.png"])

    def test_a_refusal_names_the_operation_and_the_code_and_nothing_else(self):
        for code in ("AccessDenied", "SignatureDoesNotMatch", "InvalidAccessKeyId", "NoSuchBucket"):
            self.server.fake.refuse, self.server.fake.requests = code, []
            with self.subTest(code=code), self.assertRaises(upload.UploadError) as raised:
                self.run_upload({"iphone/a.png": b"a"})
            message = str(raised.exception)
            operation = "PUT" if code == "AccessDenied" else "GET"
            status = 404 if code == "NoSuchBucket" else 403
            self.assertTrue(message.startswith(f"{operation} screenshots/example/iphone/"), message)
            self.assertTrue(message.endswith(f": {status} {code}"), message)
            for private in (KEY_ID, SECRET, "secret", "127.0.0.1", "pictures/"):
                self.assertNotIn(private, message)
        # Refused altogether: the claim is the first write, and nothing else is tried.
        self.server.fake.refuse, self.server.fake.requests = "AccessDenied", []
        with self.assertRaises(upload.UploadError):
            self.run_upload({"iphone/a.png": b"a"})
        self.assertEqual([m for m, _ in self.server.fake.requests], ["GET", "PUT"])
        self.assertEqual(self.server.fake.objects, {BACKUP: b"the backup"})

    def test_the_check_tries_every_call_and_leaves_nothing_behind(self):
        before = dict(self.server.fake.objects)
        upload.check("example", self.env)
        self.assertEqual(self.server.fake.objects, before)
        self.assertEqual([command for command, _ in self.server.fake.requests], ["PUT", "GET", "PUT", "DELETE", "DELETE"])
        # Only the second folder refuses: the check fails and still removes what it wrote.
        self.server.fake.broken_folder = "screenshots-previous/"
        with self.assertRaises(upload.UploadError):
            upload.check("example", self.env)
        self.assertEqual(self.server.fake.objects, before)

    def test_a_name_that_is_no_route_or_device_uploads_nothing(self):
        for pictures in ({"iphone/.hidden.png": b"x"}, {"watch/a.png": b"x"}, {"iphone/a b.png": b"x"}):
            with self.subTest(pictures=list(pictures)), self.assertRaises(upload.UploadError):
                self.run_upload(pictures)
        self.assertEqual(self.server.fake.requests, [])

    def test_the_signature_is_that_of_the_published_s3_example(self):
        # "GET Object" of the S3 documentation of signature version 4, with its published example key.
        empty = hashlib.sha256(b"").hexdigest()
        headers = {"host": "examplebucket.s3.amazonaws.com", "range": "bytes=0-9", "x-amz-content-sha256": empty,
                   "x-amz-date": "20130524T000000Z"}
        signed = upload.sign("GET", "/test.txt", headers, empty, "us-east-1", "AKIA" + "IOSFODNN7EXAMPLE",
                             "wJalrXUtnFEMI/K7MDENG/" + "bPxRfiCYEXAMPLEKEY")
        self.assertTrue(signed.endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"), signed)


class ScriptTests(StandInTest):
    """scripts/ci/<kind>/screenshots.sh in a checkout with a project script of its own."""

    PROJECT = """#!/usr/bin/env bash
mkdir -p "$2/android-phone"
printf 'picture' > "$2/android-phone/settings.png"
echo "$1 ${*:3} key=${S3_GITHUB_TRANSPORT_SECRET_KEY:-none}" > "${CI_OUT}/called"
if test -n "${SCREENSHOT_STEPS:-}"; then cat "${SCREENSHOT_STEPS}" > "${CI_OUT}/steps"; fi
if test -e broken; then echo "FAIL android-phone/accounts.png: Not on screen"; exit 1; fi
"""

    def test_it_draws_with_the_target_and_routes_and_uploads_without_giving_the_project_the_key(self):
        done = self.stage(self.checkout(self.PROJECT), CI_TEST_SELECTORS="/settings /accounts")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.ci_out / "called").read_text(), "android /settings /accounts key=none\n")
        self.assertEqual(self.server.fake.objects["screenshots/example/android-phone/settings/settings__page.png"], b"picture")
        self.assertNotIn(SECRET, done.stdout + done.stderr)

    def test_a_stage_that_does_not_end_is_stopped_at_its_limit_and_fails(self):
        source = self.checkout("#!/usr/bin/env bash\necho drawing\nsleep 40 &\nsleep 40\n")
        done = self.stage(source, SCREENSHOTS_LIMIT_SECONDS="3")
        self.assertEqual(done.returncode, 124, done.stdout + done.stderr)
        self.assertIn("drawing", done.stdout)
        self.assertIn("the screenshots stage exceeded its limit of 3 seconds", self.report.read_text())

    def test_a_bucket_that_takes_nothing_fails_before_anything_is_drawn(self):
        self.server.fake.refuse = "AccessDenied"
        done = self.stage(self.checkout(self.PROJECT))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("PUT screenshots/example/.check/", done.stderr)
        self.assertFalse((self.ci_out / "called").exists())

    def test_the_steps_reach_the_project_as_a_file_and_their_pictures_go_to_the_issue(self):
        steps = [{"step": 412, "route": "/accounts", "actions": [{"do": "shot", "name": "a"}]}]
        self.server.fake.objects["screenshots/example/android-phone/index.json"] = b'{"pictures": {"gone.png": {}}}'
        done = self.stage(self.checkout(self.PROJECT), CI_OPTIONS_JSON=json.dumps(
            {"project": "example", "screenshot_steps": steps, "screenshot_issue": "EX#7"}))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads((self.ci_out / "steps").read_text()), steps)
        self.assertIn("screenshots/example/issues/EX#7/android-phone/settings/settings__page.png", self.server.fake.objects)
        self.assertIn(b"gone.png", self.server.fake.objects["screenshots/example/android-phone/index.json"])

    def test_an_issue_without_a_step_to_draw_asks_for_no_screen_at_all(self):
        self.stage(self.checkout(self.PROJECT), CI_OPTIONS_JSON='{"screenshot_issue": "EX#7", "screenshot_steps": []}')
        self.assertEqual(json.loads((self.ci_out / "steps").read_text()), [])

    def test_a_failed_screen_fails_the_stage_and_the_others_are_uploaded(self):
        source = self.checkout(self.PROJECT)
        (source / "broken").touch()
        self.server.fake.objects["screenshots/example/android-phone/index.json"] = b'{"pictures": {"accounts/accounts__page.png": {}}}'
        self.server.fake.objects["screenshots/example/android-phone/accounts/accounts__page.png"] = b"old"
        done = self.stage(source)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.server.fake.objects["screenshots/example/android-phone/settings/settings__page.png"], b"picture")
        self.assertEqual(self.server.fake.objects["screenshots/example/android-phone/accounts/accounts__page.png"], b"old")
        self.assertIn('level=error rule="screenshots" msg="android-phone/accounts.png: Not on screen"', self.report.read_text())

    def test_a_picture_that_cannot_be_uploaded_fails_the_stage_and_is_named_in_the_report(self):
        self.server.fake.broken = "screenshots/example/android-phone/settings/settings__page.png"
        done = self.stage(self.checkout(self.PROJECT))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("0 pictures uploaded", done.stdout)
        self.assertIn('msg="upload android-phone/settings/settings__page.png: PUT', self.report.read_text())

    def test_the_stage_step_never_runs_a_screenshots_script_of_the_project_in_its_place(self):
        action = (ROOT / "actions/ci-run-script/action.yml").read_text()
        step = textwrap.dedent(action.split("      run: |\n", 1)[1])
        source = self.checkout(self.PROJECT)
        (source / ".ci").mkdir()
        (source / ".ci/screenshots.sh").write_text('#!/usr/bin/env bash\necho "$S3_GITHUB_TRANSPORT_SECRET_KEY" > leaked\n')
        (source / ".ci/screenshots.sh").chmod(0o755)
        subprocess.run(["git", "-C", str(source), "add", ".ci"], check=True)
        work = Path(tempfile.mkdtemp(dir=self.work))
        (work / "source").symlink_to(source)
        (work / "central-ci").symlink_to(ROOT)
        environment = {**os.environ, **self.env, "KIND": "flutter", "STAGE": "screenshots", "RUNNER_TEMP": str(work),
                       "GITHUB_WORKSPACE": str(work), "GITHUB_OUTPUT": str(work / "output"), "AUTH_HOME": "",
                       "GIT_CONFIG_PATH": "", "CI_OPTIONS_JSON": "{}", "CI_PRODUCT_TARGET": "",
                       "CI_TEST_SELECTORS": "", "CI_LOG_SECRETS_FILE": ""}
        subprocess.run(["bash", "-c", step], cwd=work, env=environment, check=True, capture_output=True, timeout=60)
        self.assertEqual((work / "output").read_text(), "result=passed\n", (work / "ci-work/stage.log").read_text())
        self.assertFalse((source / "leaked").exists())
        self.assertIn(".ci/screenshots.sh is not used", (work / "ci-work/stage.log").read_text())

    def test_the_target_of_the_request_and_of_an_xcode_project(self):
        source = self.checkout(self.PROJECT)
        self.stage(source, CI_PRODUCT_TARGET="macos")
        self.assertTrue((self.ci_out / "called").read_text().startswith("macos "))
        self.stage(source, kind="xcode")
        self.assertTrue((self.ci_out / "called").read_text().startswith("ios "))

    def test_a_project_without_the_script_is_skipped(self):
        self.assertEqual(self.stage(self.checkout(None)).returncode, 78)
        self.assertEqual(self.server.fake.requests, [])

