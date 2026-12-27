"""A screenshots job of a script that lists its app's own screens (NS-55.2 ``--list``): ``missing`` over that list and
the steps of Agent State, and the numbers of the screens in the report (NS-55.13)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts/ci"))
from test_screenshots_job import JobTest, inventory  # noqa: E402

BOTH = ["iphone", "ipad"]


def screen(route: str, state: str | None = None, devices: list = BOTH) -> dict:
    return {"route": route, "state": state, "devices": devices}


# "/" and "/settings" are routes of Agent State too; "/plants" has no step and no route there.
LISTED = [screen("/"), screen("/settings"), screen("/plants"), screen("/plants", "empty", ["ipad"])]


class ListTests(JobTest):
    def setUp(self):
        super().setUp()
        self.supports("missing devices appearances routes steps list")
        self.app(LISTED)

    def app(self, screens):
        (self.source / "list").write_text(screens if isinstance(screens, str) else json.dumps(screens))

    def run_job(self, options=None, answer=None) -> list:
        (self.ci_out / "calls").unlink(missing_ok=True)
        self.passed(self.job(options, answer=answer))
        return self.calls()

    def test_missing_draws_a_screen_that_only_the_app_lists_and_then_nothing(self):
        calls = self.run_job({"scope": "missing"}, inventory(steps=[]))
        drawn = {device: sorted(c["routes"]) for c in calls for device in c["devices"]}
        self.assertEqual(drawn, {"iphone": ["/", "/plants", "/settings"],
                                 "ipad": ["/", "/plants", "/plants@empty", "/settings"]})
        self.assertIn("screenshots/example/ipad/plants/plants__page__state-empty.png", self.server.fake.objects)
        self.assertEqual(self.run_job({"scope": "missing"}, inventory(steps=[])), [])
        self.assertEqual(self.reported()["screens"]["devices"]["iphone"],
                         {"total": 3, "light": {"missing": 0}, "dark": {"missing": 3}})

    def test_a_step_without_actions_takes_the_picture_of_its_screen_which_is_drawn_once(self):
        steps = [{"step": 9, "route": "/plants", "state": "empty", "device": "", "actions": []}]
        routes = [{"route": "/plants", "devices": BOTH}]
        calls = self.run_job({"scope": "missing"}, inventory(routes=routes, steps=steps))
        drawn = [(device, route) for c in calls for device in c["devices"] for route in c["routes"]]
        self.assertEqual(len(drawn), len(set(drawn)))
        # Only the iPad lists the empty state: there its route draws it, the iPhone is asked for the step.
        self.assertEqual([c for c in calls if c["steps"]],
                         [{"routes": [], "steps": [9], "devices": ["iphone"], "appearances": ["light"]}])
        self.assertIn("screenshots/example/ipad/plants/plants__page__state-empty__step-9.png", self.server.fake.objects)
        self.assertEqual(self.run_job({"scope": "missing"}, inventory(routes=routes, steps=steps)), [])

    def test_the_report_counts_the_screens_of_this_jobs_devices_after_the_job(self):
        self.run_job({"devices": ["iphone"]}, inventory(devices=["iphone"]))
        report = self.reported()
        screens = report["screens"]
        self.assertEqual(screens["devices"], {"iphone": {"total": 3, "light": {"missing": 1}, "dark": {"missing": 3}}})
        self.assertEqual((screens["commit"], screens["at"]), (report["commit"], report["stock"]["at"]))
        self.assertEqual(screens["supports"], ["appearances", "devices", "list", "missing", "routes", "steps"])

    def test_a_script_without_list_is_not_asked_and_reports_no_screens(self):
        self.supports("missing devices appearances routes steps")
        self.app("not a list")
        calls = self.run_job({"scope": "missing"}, inventory(steps=[]))
        self.assertEqual([c["routes"] for c in calls], [["/", "/settings"]])
        self.assertNotIn("screens", self.reported())

    def test_a_job_of_an_issue_reports_no_screens(self):
        self.run_job({"screenshot_issue": "DEMO-1", "screenshot_steps": [{"step": 7, "route": "/settings"}]})
        self.assertNotIn("screens", self.reported())

    def test_a_list_that_cannot_be_read_fails_before_anything_is_drawn(self):
        for listed in ("not a list", json.dumps([screen("plants")])):
            with self.subTest(listed=listed):
                self.app(listed)
                done = self.job()
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("--list ios", done.stderr)
                self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
