"""Pictures taken on a machine (Agent State NS-55.16): many files, one that fails beside the others, one report, no key in
the output; against the stand-ins of the bucket and of Agent State."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_screenshots import SECRET, StandInTest  # noqa: E402
from test_screenshots_job import STATE_KEY, AgentState  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"
OLD, NEW = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"
NAME = "screenshots/example/iphone/reports/reports__open_list__step-7__walk.png"


class FilesTests(StandInTest):
    def setUp(self):
        super().setUp()
        self.state = ThreadingHTTPServer(("127.0.0.1", 0), AgentState)
        self.state.calls, self.state.replies = [], {"report_capture": [(200, {"pictures": 0})]}
        threading.Thread(target=self.state.serve_forever, daemon=True).start()
        self.addCleanup(self.state.server_close)
        self.addCleanup(self.state.shutdown)

    def item(self, ident: int, content: bytes = PNG, committed_at: str = NEW, **facts) -> dict:
        path = self.work / f"shot-{ident}.png"
        path.write_bytes(content)
        return {"id": ident, "path": str(path), "sha256": hashlib.sha256(content).hexdigest(), "device": "iphone",
                "route": "/reports", "step": 7, "action": "open_list", "appearance": "light",
                "commit": ("b" if committed_at == NEW else "a") * 40, "committed_at": committed_at, **facts}

    def send(self, files: list, issue: str = "") -> tuple[dict, subprocess.CompletedProcess]:
        listed = self.work / "list.json"
        listed.write_text(json.dumps({"project": "example", "issue": issue, "files": files}))
        env = {**self.env, "PATH": "/usr/bin:/bin", "AGENT_STATE_URL": f"http://127.0.0.1:{self.state.server_port}",
               "AGENT_STATE_KEY": STATE_KEY, "CI_SCREENSHOT_JOB": "job-1"}
        done = subprocess.run([sys.executable, str(ROOT / "scripts/ci/screenshots_files.py"), str(listed)], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout.splitlines()[-1]), done

    def reports(self) -> list:
        return [body["p_result"] for name, body, _ in self.state.calls if name == "report_capture"]

    def test_ten_files_one_broken_one_report_and_no_key_in_the_output(self):
        files = [self.item(n, PNG + bytes([n]), step=n, action="page") for n in range(1, 11)]
        files[3]["path"] = str(self.work / "gone.png")
        out, done = self.send(files)
        self.assertEqual([r["ok"] for r in out["results"]], [n != 3 for n in range(10)])
        self.assertIn("No such file", out["results"][3]["why"])
        self.assertIsNone(out["report"])
        report = self.reports()
        self.assertEqual(len(report), 1)
        self.assertEqual(len(report[0]["pictures"]), 9)
        self.assertEqual(report[0]["stock"]["devices"], {"iphone": {"light": 9}})
        for picture in report[0]["pictures"]:
            self.assertEqual(picture["sha256"], hashlib.sha256(self.server.fake.objects[picture["key"]]).hexdigest())
            self.assertTrue(picture["key"].endswith("__walk.png"))
            self.assertNotIn("source", picture)  # an Agent State that sends no takes_place refuses it
        self.assertNotIn(SECRET, done.stdout + done.stderr)
        self.assertNotIn(STATE_KEY, done.stdout + done.stderr)

    def test_a_list_that_says_which_take_the_place_is_reported_with_the_source(self):
        out, _ = self.send([self.item(1, takes_place=True), self.item(2, step=8, takes_place=False)])
        self.assertEqual([r["ok"] for r in out["results"]], [True, True])
        self.assertEqual([(p["key"], p["source"]) for p in self.reports()[0]["pictures"]],
                         [(NAME.replace("__walk", ""), "walk"), (NAME.replace("step-7", "step-8"), "walk")])

    def test_an_earlier_build_does_not_replace_a_later_one_and_a_later_one_does(self):
        self.send([self.item(1, PNG + b"new")])
        out, _ = self.send([self.item(1, PNG + b"old", committed_at=OLD)])
        self.assertEqual((out["results"][0]["newer"], self.server.fake.objects[NAME]), (True, PNG + b"new"))
        self.assertTrue(self.reports()[-1]["pictures"][0]["newer"])
        unknown, _ = self.send([self.item(1, PNG + b"of before", committed_at="", commit="unknown")])
        self.assertTrue(unknown["results"][0]["newer"])
        self.send([self.item(1, PNG + b"again")])
        self.assertEqual(self.server.fake.objects[NAME], PNG + b"again")
        previous = NAME.replace("screenshots/", "screenshots-previous/", 1)
        self.assertEqual(self.server.fake.objects[previous], PNG + b"new")

    def test_a_refused_upload_and_a_file_that_is_no_picture_are_said(self):
        self.server.fake.broken = "reports__open_list__step-7__walk.png"
        out, _ = self.send([self.item(1), self.item(2, b"text", step=8), self.item(3, step=9)])
        self.assertEqual([r["ok"] for r in out["results"]], [False, False, True])
        self.assertIn("not a PNG", out["results"][1]["why"])
        self.assertEqual([p["step"] for p in self.reports()[0]["pictures"]], [9])

    def test_the_pictures_of_an_issue_lie_in_its_folder(self):
        out, _ = self.send([self.item(1, route="", step=4, action="open_settings")], issue="EX#3")
        self.assertEqual(out["results"][0]["key"],
                         "screenshots/example/issues/EX#3/iphone/_no-route/_no-route__open_settings__step-4__walk.png")


if __name__ == "__main__":
    unittest.main()
