"""A screenshots job with Agent State (NS-55.11 to NS-55.13): the scopes, the one read and the one report, what a scan
found and the keys, against local stand-ins of Agent State and the bucket."""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts/ci"))
import screenshots_names as names  # noqa: E402
import screenshots_scope as scope  # noqa: E402
from test_screenshots import SECRET, StandInTest  # noqa: E402

STATE_KEY = "stand-in-agent-state-key"

# The project's script: notes each call, then draws what it is asked for.
PROJECT = """#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ["CI_OUT"], "environ"), "a") as log:
    log.write(json.dumps(dict(os.environ)))
if sys.argv[1] == "--supports":
    print(open("supports").read())
    sys.exit(0)
if sys.argv[1] == "--list":
    print(open("list").read())
    sys.exit(0)
target, out, *routes = sys.argv[1:]
steps = os.environ.get("SCREENSHOT_STEPS")
steps = json.load(open(steps)) if steps else None
devices = os.environ.get("SCREENSHOT_DEVICES", "iphone ipad").split()
appearances = os.environ.get("SCREENSHOT_APPEARANCES", "light").split()
with open(os.path.join(os.environ["CI_OUT"], "calls"), "a") as log:
    log.write(json.dumps({"routes": routes, "steps": None if steps is None else [s["step"] for s in steps],
                          "devices": devices, "appearances": appearances}) + "\\n")
names = []
if steps is None:
    names = [("index" + r[1:]) if r == "/" or r.startswith("/@") else r.lstrip("/") for r in routes or ["/", "/settings"]]
for step in steps or []:
    name = step["route"].replace("@dark", "").strip("/") or "index"
    shots = [a["name"] for a in step.get("actions", []) if a["do"] == "shot"]
    names += [f"{name}@{step['step']}-{shot}" for shot in shots] or [name]
for device in devices:
    for appearance in appearances:
        for name in names:
            path = os.path.join(out, device, name + ("@dark" if appearance == "dark" else "") + ".png")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").write(device + " " + name + " " + appearance)
scan = os.environ.get("SCREENSHOT_DISCOVERY")
if scan and os.path.exists("found.json"):
    open(scan, "w").write(open("found.json").read())
"""


class AgentState(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        name = self.path.removeprefix("/rpc/")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((name, body, dict(self.headers)))
        status, reply = self.server.replies[name].pop(0) if len(self.server.replies[name]) > 1 else self.server.replies[name][0]
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def inventory(**changes) -> dict:
    return {"project": "example", "commit": None, "scope": "full", "devices": ["ipad", "iphone"], "appearances": ["light"],
            "routes": [{"route": "/", "devices": ["ipad", "iphone"]}, {"route": "/settings", "devices": ["ipad", "iphone"]}],
            "steps": [{"step": 7, "route": "/settings", "state": "", "control": "add", "device": "", "kind": "ui",
                       "actions": [{"do": "tap", "on": "add"}, {"do": "shot", "name": "tap_add"}]}], **changes}


class JobTest(StandInTest):
    def setUp(self):
        super().setUp()
        self.state = ThreadingHTTPServer(("127.0.0.1", 0), AgentState)
        self.state.calls, self.state.replies = [], {"report_capture": [(200, {"pictures": 0})]}
        threading.Thread(target=self.state.serve_forever, daemon=True).start()
        self.addCleanup(self.state.server_close)
        self.addCleanup(self.state.shutdown)
        self.source = self.checkout(PROJECT)
        self.supports("missing devices appearances routes steps discover")

    def supports(self, words: str):
        (self.source / "supports").write_text(words)

    def job(self, options=None, target="ios", selectors="", answer=None, **env):
        self.state.calls.clear()
        self.state.replies["get_capture_inventory"] = [(200, answer or inventory())]
        url = f"http://127.0.0.1:{self.state.server_port}"
        return self.stage(self.source, kind="xcode", CI_PRODUCT_TARGET=target, CI_TEST_SELECTORS=selectors,
                          CI_OPTIONS_JSON=json.dumps({"devices": ["ipad", "iphone"], "appearances": ["light"], **(options or {})}),
                          AGENT_STATE_URL=url, AGENT_STATE_KEY=STATE_KEY, CI_SCREENSHOT_JOB="job-1", **env)

    def calls(self) -> list:
        file = self.ci_out / "calls"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def reported(self) -> dict:
        reports = [body for name, body, _ in self.state.calls if name == "report_capture"]
        self.assertEqual(len(reports), 1, self.state.calls)
        self.assertEqual(reports[0]["p_job"], "job-1")
        return reports[0]["p_result"]

    def passed(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def entries(self, device: str) -> dict:
        return json.loads(self.server.fake.objects[f"screenshots/example/{device}/index.json"])["pictures"]


class ReadAndReportTests(JobTest):
    def test_one_read_one_report_and_the_report_names_what_is_in_the_bucket(self):
        done = self.job()
        self.passed(done)
        self.assertEqual([name for name, _, _ in self.state.calls], ["get_capture_inventory", "report_capture"])
        headers = {k.lower(): v for k, v in self.state.calls[0][2].items()}
        self.assertEqual((headers["apikey"], headers["content-profile"]), (STATE_KEY, "agent_state_api"))
        report = self.reported()
        self.assertEqual(sorted(report), ["commit", "committed_at", "devices", "pictures", "stock"])
        self.assertEqual(len(report["pictures"]), 6)  # two screens and one shot, on two devices
        for picture in report["pictures"]:
            self.assertEqual(picture["source"], "ci")
            content = self.server.fake.objects[picture["key"]]
            self.assertEqual((picture["sha256"], picture["size"]), (hashlib.sha256(content).hexdigest(), len(content)))
        self.assertEqual(report["stock"]["devices"], {"ipad": {"light": 3}, "iphone": {"light": 3}})
        shot = next(p for p in report["pictures"] if p["step"] == 7 and p["device"] == "iphone")
        self.assertEqual({k: shot[k] for k in ("route", "state", "action", "appearance")},
                         {"route": "/settings", "state": None, "action": "tap_add", "appearance": "light"})
        entry = self.entries("iphone")["settings/settings__tap_add__step-7.png"]
        for fact in ("sha256", "size", "route", "state", "step", "action", "device", "appearance", "commit", "at"):
            self.assertIn(fact, entry)

    def test_the_project_gets_no_key_and_none_is_printed(self):
        done = self.job({"scope": "missing"})
        self.passed(done)
        seen = (self.ci_out / "environ").read_text()
        for private in (SECRET, STATE_KEY):
            self.assertNotIn(private, seen)
            self.assertNotIn(private, done.stdout + done.stderr)
        for name in ("AGENT_STATE_URL", "S3_ENDPOINT", "CI_REPORT_FILE"):
            self.assertNotIn(f'"{name}"', seen)

    def test_a_refused_report_fails_the_job_with_its_reason(self):
        self.state.replies["report_capture"] = [(400, {"message": "capture_reported", "details": "something else"})]
        done = self.job()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("report_capture: capture_reported: something else", done.stderr)
        self.assertIn("capture_reported", self.report_text())
        self.assertNotIn(STATE_KEY, done.stdout + done.stderr)
        self.assertNotIn(str(self.state.server_port), done.stdout + done.stderr)

    def report_text(self) -> str:
        return self.report.read_text()

    def test_a_server_error_is_tried_again_with_the_same_report(self):
        self.state.replies["report_capture"] = [(503, {}), (200, {"pictures": 6})]
        self.passed(self.job())
        first, second = [body for name, body, _ in self.state.calls if name == "report_capture"]
        self.assertEqual(first, second)

    def test_a_job_that_does_not_run_draws_nothing(self):
        url = f"http://127.0.0.1:{self.state.server_port}"
        self.state.replies["get_capture_inventory"] = [(400, {"message": "job_not_running", "details": "no job"})]
        done = self.stage(self.source, kind="xcode", AGENT_STATE_URL=url, AGENT_STATE_KEY=STATE_KEY,
                          CI_SCREENSHOT_JOB="job-1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("job_not_running", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_picture_that_was_not_uploaded_is_not_reported(self):
        self.server.fake.broken = "screenshots/example/iphone/settings/settings__page.png"
        done = self.job()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        keys = [p["key"] for p in self.reported()["pictures"]]
        self.assertEqual(len(keys), 5)
        self.assertNotIn(self.server.fake.broken, keys)

    def test_a_client_without_a_job_id_draws_and_uploads_as_before(self):
        done = self.stage(self.source, kind="xcode", AGENT_STATE_URL="http://127.0.0.1:1", AGENT_STATE_KEY=STATE_KEY)
        self.passed(done)
        self.assertIn("screenshots/example/iphone/settings/settings__page.png", self.server.fake.objects)
        done = self.stage(self.source, kind="xcode", CI_OPTIONS_JSON='{"scope": "missing"}')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.calls(), [])


class ScopeTests(JobTest):
    def test_missing_draws_exactly_the_deleted_picture_and_then_nothing(self):
        self.passed(self.job({"appearances": ["dark", "light"]}, answer=inventory(appearances=["dark", "light"])))
        index = "screenshots/example/iphone/index.json"
        document = json.loads(self.server.fake.objects[index])
        del document["pictures"]["settings/settings__page__dark.png"]
        self.server.fake.objects[index] = json.dumps(document).encode()
        options = {"scope": "missing", "appearances": ["dark", "light"]}
        self.passed(self.job(options, answer=inventory(appearances=["dark", "light"])))
        self.assertEqual(self.calls(), [{"routes": ["/settings"], "steps": None, "devices": ["iphone"], "appearances": ["dark"]}])
        self.assertEqual([p["key"] for p in self.reported()["pictures"]], ["screenshots/example/iphone/settings/settings__page__dark.png"])
        done = self.job(options, answer=inventory(appearances=["dark", "light"]))
        self.passed(done)
        self.assertIn("nothing to draw", done.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.reported()["pictures"], [])
        both = {"light": 3, "dark": 3}
        self.assertEqual(self.reported()["stock"]["devices"], {"ipad": both, "iphone": both})

    def test_the_count_is_of_every_device_folder_and_not_of_an_issue(self):
        folder = "screenshots/example"
        self.server.fake.objects[f"{folder}/web/index.json"] = json.dumps({"pictures": {"a.png": {}, "b.png": {"appearance": "dark"}}}).encode()
        self.server.fake.objects[f"{folder}/issues/AA-1/web/index.json"] = json.dumps({"pictures": {"c.png": {}}}).encode()
        self.passed(self.job())
        stock = self.reported()["stock"]
        self.assertEqual(stock["devices"]["web"], {"other": 1, "dark": 1})
        self.assertRegex(stock["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_missing_in_an_empty_bucket_draws_the_screens_and_the_steps(self):
        self.passed(self.job({"scope": "missing"}))
        both = {"devices": ["ipad", "iphone"], "appearances": ["light"]}
        self.assertEqual(self.calls(), [{"routes": ["/", "/settings"], "steps": None, **both},
                                        {"routes": [], "steps": [7], **both}])

    def test_the_script_is_told_when_the_inventory_and_not_the_job_names_what_is_drawn(self):
        steps = [{"step": 7, "route": "/settings"}]
        cases = [({}, "", True), ({"scope": "missing"}, "", True), ({"scope": "routes"}, "/settings", False),
                 ({"scope": "steps", "screenshot_steps": steps}, "", False),
                 ({"screenshot_issue": "AA-1", "screenshot_steps": steps}, "", False),
                 ({"scope": "missing", "screenshot_issue": "AA-1", "screenshot_steps": steps}, "", False)]
        for options, selectors, told in cases:
            self.server.fake.objects.clear()
            with self.subTest(options=options):
                self.passed(self.job(options, selectors=selectors, SCREENSHOT_FROM_INVENTORY="stale"))
                log = (self.ci_out / "environ").read_text()
                self.assertEqual('"SCREENSHOT_FROM_INVENTORY": "1"' in log, told)
                self.assertNotIn("stale", log)

    def test_routes_and_steps_draw_only_what_is_named(self):
        self.passed(self.job({"scope": "routes"}, selectors="/settings"))
        self.assertEqual([(c["routes"], c["steps"]) for c in self.calls()], [(["/settings"], None)])
        steps = [{"step": 7, "route": "/settings", "actions": [{"do": "shot", "name": "tap_add"}]}]
        self.passed(self.job({"scope": "steps", "steps": [7], "screenshot_steps": steps}))
        self.assertEqual([(c["routes"], c["steps"]) for c in self.calls()], [([], [7])])

    def test_a_job_of_one_target_draws_only_its_devices(self):
        self.supports("devices")
        (self.source / "tools/screenshots.sh").write_text(PROJECT.replace('"SCREENSHOT_DEVICES", "iphone ipad"',
                                                                         '"UNSET", "iphone ipad web"'))
        self.passed(self.job({"devices": ["iphone", "web"]}, answer=inventory(devices=["iphone", "web"])))
        self.assertEqual({p["device"] for p in self.reported()["pictures"]}, {"iphone"})
        self.assertNotIn("screenshots/example/web/settings/settings__page.png", self.server.fake.objects)

    def test_a_job_whose_devices_are_all_of_another_target_passes_with_nothing_to_draw(self):
        self.supports("")
        done = self.job({"devices": ["web"]}, answer=inventory(devices=["web"]))
        self.passed(done)
        self.assertIn("nothing to draw", done.stdout)
        self.assertEqual((self.calls(), self.reported()["pictures"]), ([], []))

    def test_an_option_the_script_does_not_support_is_refused_and_nothing_is_drawn(self):
        cases = {"missing": {"scope": "missing"}, "appearances": {"appearances": ["dark"]}, "discover": {"discover": True},
                 "devices": {"devices": ["iphone"]}}
        for word, options in cases.items():
            for script in (PROJECT, PROJECT.replace("--supports", "--none")):
                (self.source / "tools/screenshots.sh").write_text(script)
                self.supports("routes steps")
                with self.subTest(option=word, asked="--supports" in script):
                    answer = inventory(devices=options.get("devices", ["iphone", "ipad"]),
                                       appearances=options.get("appearances", ["light"]))
                    done = self.job(options, answer=answer)
                    self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                    self.assertIn(f"does not support: {word}", done.stderr)
                    self.assertEqual(self.calls(), [])
                    self.assertEqual([name for name, _, _ in self.state.calls], ["get_capture_inventory"])

    def test_a_whole_run_keeps_the_pictures_of_walkers_and_of_an_appearance_it_did_not_draw(self):
        kept = ["settings/settings__page__walk.png", "settings@dark.png"]
        self.server.fake.objects["screenshots/example/iphone/index.json"] = json.dumps(
            {"pictures": {name: {} for name in [*kept, "gone.png"]}}).encode()
        self.passed(self.job())
        self.assertEqual(sorted(set(self.entries("iphone")) & {*kept, "gone.png"}), sorted(kept))


class TargetTests(JobTest):
    """A job of target ios with steps written for macos."""

    def inventory(self, **changes) -> dict:
        macos = {"state": "", "device": "", "kind": "ui", "target": "macos"}
        steps = [{**inventory()["steps"][0], "target": "ios"},
                 {**macos, "step": 8, "route": "/desktop", "actions": [{"do": "shot", "name": "open_menu"}]},
                 {**macos, "step": 9, "route": "/settings"}]
        routes = [*inventory()["routes"], {"route": "/desktop", "devices": ["ipad", "iphone"]}]
        return inventory(steps=steps, routes=routes, **changes)

    def assert_none_of_macos(self):
        for call in self.calls():
            self.assertNotIn("/desktop", call["routes"])
            self.assertFalse({8, 9} & set(call["steps"] or []), call)
        for picture in self.reported()["pictures"]:
            self.assertNotIn(picture["step"], (8, 9))

    def test_no_scope_draws_or_names_a_step_of_another_target(self):
        written = [{"step": s["step"], "route": s["route"], "target": s["target"], "actions": s.get("actions") or []}
                   for s in self.inventory()["steps"]]
        cases = [({}, ""), ({"scope": "missing"}, ""), ({"scope": "routes"}, "/settings /desktop"),
                 ({"scope": "steps", "screenshot_steps": written}, "")]
        for options, selectors in cases:
            self.server.fake.objects.clear()
            with self.subTest(options=options, selectors=selectors):
                self.passed(self.job(options, selectors=selectors, answer=self.inventory()))
                self.assertTrue(self.calls())
                self.assert_none_of_macos()

    def test_a_step_of_a_device_the_job_does_not_draw_is_dropped_unless_listed_by_number(self):
        foreign = [{**inventory()["steps"][0], "step": step, "device": device}
                   for step, device in ((11, "android-phone"), (12, "ipad"))]
        answer = inventory(devices=["iphone"], steps=[*inventory()["steps"], *foreign])
        for options in ({}, {"scope": "missing"}):
            self.server.fake.objects.clear()
            with self.subTest(options=options):
                self.passed(self.job({**options, "devices": ["iphone"]}, answer=answer))
                drawn = {step for call in self.calls() for step in call["steps"] or []}
                self.assertEqual(drawn, {7})
        listed = [{"step": 11, "route": "/settings", "device": "android-phone"}]
        self.passed(self.job({"scope": "steps", "screenshot_steps": listed}, answer=answer))
        self.assertEqual([call["steps"] for call in self.calls()], [[11]])

    def test_missing_becomes_empty(self):
        self.passed(self.job({"scope": "missing"}, answer=self.inventory()))
        done = self.job({"scope": "missing"}, answer=self.inventory())
        self.passed(done)
        self.assertEqual(self.calls(), [])
        self.assertIn("nothing to draw", done.stdout)

    def test_only_routes_of_another_target_draws_nothing_and_never_every_screen(self):
        self.passed(self.job({"scope": "routes"}, selectors="/desktop", answer=self.inventory()))
        self.assertEqual(self.calls(), [])


class SecondRunTests(JobTest):
    def test_a_full_job_runs_once_when_the_tour_wrote_every_step_picture(self):
        step = {"step": 7, "route": "/settings", "state": "", "device": "", "kind": "ui"}
        self.passed(self.job(answer=inventory(steps=[step])))
        self.assertEqual([c["steps"] for c in self.calls()], [None])
        self.assertIn("screenshots/example/iphone/settings/settings__page__step-7.png", self.server.fake.objects)

    def test_the_second_run_holds_only_what_the_tour_did_not_write(self):
        base = {"route": "/settings", "device": "", "kind": "ui"}
        steps = [{**base, "step": 5, "state": ""}, {**base, "step": 6, "state": "empty"},
                 {**base, "step": 7, "state": "", "actions": [{"do": "shot", "name": "tap_add"}]}]
        self.passed(self.job(answer=inventory(steps=steps)))
        self.assertEqual([c["steps"] for c in self.calls()], [None, [6, 7]])


class DiscoveryTests(JobTest):
    ROUTE = {"route": "/settings", "title": "Settings",
             "controls": [{"control": "add", "state": "", "kind": "ui"}, {"control": "Delete", "state": "", "kind": "ui"}],
             "unreached": [{"control": "Delete", "why": "not_safe"}]}

    def found(self, route: dict, **iphone):
        devices = {"iphone": {"complete": True, "routes": [route], **iphone},
                   "ipad": {"complete": True, "routes": [route]}}
        (self.source / "found.json").write_text(json.dumps({"devices": devices}))

    def test_what_a_scan_found_is_reported(self):
        self.found(self.ROUTE)
        self.passed(self.job({"discover": True}))
        kept = {"complete": True, "routes": [self.ROUTE]}
        self.assertEqual(self.reported()["devices"], {"iphone": kept, "ipad": kept})

    def test_a_cut_list_is_reported_and_the_job_passes(self):
        self.found(self.ROUTE, cut=4)
        self.passed(self.job({"discover": True}))
        self.assertEqual(self.reported()["devices"]["iphone"]["cut"], 4)

    def test_a_scan_that_is_not_kept_is_reported_then_fails_and_no_line_names_a_route(self):
        self.found(self.ROUTE, complete=False, why="screens failed: /secret-route")
        done = self.job({"discover": True})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        devices = self.reported()["devices"]
        self.assertEqual(devices["iphone"]["why"], "screens failed: /secret-route")
        self.assertTrue(devices["ipad"]["complete"])
        self.assertEqual(len(self.reported()["pictures"]), 6)
        line = "the scan of iphone was not kept (1 screens read)"
        for text in (done.stdout, self.report.read_text()):
            self.assertIn(line, text)
            self.assertNotIn("secret-route", text)
            self.assertNotIn("the scan of ipad", text)

    def test_an_entry_that_cannot_be_stored_is_left_out_and_the_scan_is_not_complete(self):
        self.found({**self.ROUTE, "unreached": [{"control": "Delete", "why": "scary"}]})
        done = self.job({"discover": True})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        value = self.reported()["devices"]["iphone"]
        self.assertEqual((value["complete"], value["routes"][0]["unreached"]), (False, []))
        self.assertEqual(value["why"], "part of what the scan found could not be stored")
        self.assertIn("not an unreached control", done.stdout)

    def test_a_scan_that_wrote_nothing_fails(self):
        done = self.job({"discover": True})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("SCREENSHOT_DISCOVERY was not written", done.stdout)
        self.assertEqual({device: value["why"] for device, value in self.reported()["devices"].items()},
                         {"ipad": "the run did not finish", "iphone": "the run did not finish"})

    def test_a_scan_with_nothing_missing_opens_the_screens_and_uploads_nothing(self):
        self.passed(self.job())
        before = dict(self.server.fake.objects)
        self.found(self.ROUTE)
        self.passed(self.job({"scope": "missing", "discover": True}))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.reported()["pictures"], [])
        self.assertEqual(self.server.fake.objects, before)


class StepNameTests(unittest.TestCase):
    def test_a_picture_of_a_screen_belongs_to_the_steps_of_its_state_and_device(self):
        steps = [{"step": 1, "route": "/a@empty"}, {"step": 2, "route": "/a", "device": "ipad"}, {"step": 3, "route": "/a"}]
        def numbers(file, device):
            return [p["step"] for p in names.described(file, steps, device)]
        self.assertEqual(numbers("a.png", "iphone"), [3])
        self.assertEqual(numbers("a.png", "ipad"), [None])  # two steps share it
        self.assertEqual(numbers("a@empty.png", "iphone"), [1])

    def test_a_step_the_job_does_not_name_still_shares_the_screen(self):
        inventory = {"steps": [{"step": 1, "route": "/a"}, {"step": 2, "route": "/a"}, {"step": 3, "route": "/b"}]}
        job = scope.Job({"screenshot_steps": [{"step": 1, "route": "/a"}, {"step": 3, "route": "/b"}]}, "ios", [], inventory)
        steps = scope.upload_steps(job)
        self.assertEqual([names.described(f, steps, "iphone")[0]["step"] for f in ("a.png", "b.png")], [None, 3])


if __name__ == "__main__":
    unittest.main()
