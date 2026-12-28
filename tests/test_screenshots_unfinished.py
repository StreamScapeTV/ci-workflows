"""A step of an unfinished issue fails no whole screenshot run (Agent State NS-55.11). The read marks it ``unfinished``;
a step of an issue in the walkthrough stage or done, and a step of none, carry no mark, as all steps did before."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts/ci"))
import screenshots_unfinished  # noqa: E402
import screenshots_scope as scope  # noqa: E402
from test_screenshots_job import PROJECT, JobTest, inventory  # noqa: E402

# The project's script, which says a FAIL line for each picture that fails.json names and then draws it not.
FAILING = PROJECT.replace("""        for name in names:
""", """        for name in names:
            fails = json.load(open("fails.json")) if os.path.exists("fails.json") else {}
            if name in fails:
                print(f"FAIL {device}/{name}.png: {fails[name]}", flush=True)
                open(os.path.join(os.environ["CI_OUT"], "failed"), "w").close()
                continue
""") + """if os.path.exists(os.path.join(os.environ["CI_OUT"], "failed")):
    os.remove(os.path.join(os.environ["CI_OUT"], "failed"))
    sys.exit(int(os.environ.get("EXITS", "1")))
"""
SHOT, WHY = "settings@7-tap_add", "step 7: action 1 tap \"add\": not on screen"
ACTIONS = [{"do": "tap", "on": "add"}, {"do": "shot", "name": "tap_add"}]
STEP = {"step": 7, "route": "/settings", "state": "", "device": "", "kind": "ui", "actions": ACTIONS}
PLAIN = {"step": 9, "route": "/settings", "state": "", "device": "", "kind": "ui"}
SHOT_KEY = "screenshots/example/iphone/settings/settings__tap_add__step-7.png"
PAGE_KEY = "screenshots/example/iphone/settings/settings__page__step-9.png"


def read(*steps, unfinished=True, **changes) -> dict:
    return inventory(steps=[{**s, **({"unfinished": True} if unfinished else {})} for s in steps], **changes)


class UnfinishedTest(JobTest):
    def setUp(self):
        super().setUp()
        (self.source / "tools/screenshots.sh").write_text(FAILING)

    def fails(self, **names):
        (self.source / "fails.json").write_text(json.dumps(names))

    def test_a_whole_run_passes_with_a_line_not_drawn_and_a_step_of_a_finished_issue_or_of_none_fails(self):
        self.fails(**{SHOT: WHY})
        for options in ({}, {"scope": "missing"}):
            with self.subTest(options=options):
                self.server.fake.objects.clear()
                done = self.job(options, answer=read(STEP))
                self.passed(done)
                self.assertIn('not drawn: step 7: action 1 tap "add": not on screen (iphone/', done.stdout)
                self.assertNotIn("FAIL ", done.stdout)
                self.assertNotIn(SHOT_KEY, self.server.fake.objects)
                self.assertNotIn(7, [p["step"] for p in self.reported()["pictures"]])
                done = self.job(options, answer=read(STEP, unfinished=False))
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("FAIL ipad/settings@7-tap_add.png: step 7:", done.stdout)

    def test_a_step_named_by_its_number_or_through_an_issue_fails_as_before(self):
        self.fails(**{SHOT: WHY})
        named = {"screenshot_steps": [{k: STEP[k] for k in ("step", "route", "actions")}]}
        for options in ({"scope": "steps", "steps": [7], **named}, {"screenshot_issue": "AA-1", **named}):
            with self.subTest(options=options):
                done = self.job(options, answer=read(STEP))
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertNotIn("not drawn:", done.stdout)

    def test_another_failure_or_a_broken_run_still_fails(self):
        self.fails(**{SHOT: WHY, "index": "a layout error"})
        done = self.job(answer=read(STEP))
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("not drawn: step 7:", done.stdout)
        self.assertIn("FAIL ipad/index.png: a layout error", done.stdout)
        self.fails(**{SHOT: WHY})
        self.assertEqual(self.job(answer=read(STEP), EXITS="3").returncode, 1)

    def test_a_whole_run_keeps_the_older_pictures_and_still_moves_away_one_that_is_gone(self):
        self.passed(self.job(answer=read(STEP, PLAIN)))
        before = {key: self.server.fake.objects[key] for key in (SHOT_KEY, PAGE_KEY)}
        index = "screenshots/example/iphone/index.json"
        listed = json.loads(self.server.fake.objects[index])
        listed["pictures"]["gone/gone__page.png"] = {}
        self.server.fake.objects[index] = json.dumps(listed).encode()
        self.fails(**{SHOT: WHY, "settings": "the screen threw"})
        done = self.job(answer=read(STEP, PLAIN))
        self.passed(done)
        self.assertIn("not drawn: step 9: the screen threw (iphone/settings.png)", done.stdout)
        for key, content in before.items():
            self.assertEqual(self.server.fake.objects[key], content)
            self.assertIn(key.removeprefix("screenshots/example/iphone/"), self.entries("iphone"))
        self.assertNotIn("gone/gone__page.png", self.entries("iphone"))

    def test_the_screen_of_a_finished_step_fails(self):
        self.fails(settings="the screen threw")
        done = self.job(answer=read(PLAIN, unfinished=False))
        self.assertEqual(done.returncode, 1, done.stdout)

    def test_a_scan_with_a_screen_that_was_not_opened_is_not_complete(self):
        found = {"devices": {device: {"complete": True, "routes": []} for device in ("ipad", "iphone")}}
        (self.source / "found.json").write_text(json.dumps(found))
        self.passed(self.job({"discover": True}, answer=read(PLAIN)))
        self.assertTrue(self.reported()["devices"]["iphone"]["complete"])
        self.fails(settings="the screen threw")
        done = self.job({"discover": True}, answer=read(PLAIN))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        value = self.reported()["devices"]["iphone"]
        self.assertEqual((value["complete"], value["why"]), (False, "a screen of an unfinished step was not drawn"))


class LineTests(unittest.TestCase):
    """What a FAIL line has to say to be about a step."""

    def unfinished(self, *steps, options=None) -> screenshots_unfinished.Unfinished:
        return screenshots_unfinished.Unfinished(scope.Job(options or {}, "ios", [], read(*steps)))

    def test_the_line_names_the_step_or_its_picture(self):
        found = self.unfinished(STEP, PLAIN, {"step": 8, "route": "/list", "state": "empty"})
        for failure, number in (("step 7: no", 7), ("iphone/settings.png: step 7: no", 7),
                                ("iphone/settings@7-tap_add.png: no", 7), ("iphone/list@empty@dark.png: no", 8)):
            with self.subTest(failure=failure):
                self.assertTrue(found.lines(failure)[0].startswith(f"not drawn: step {number}: no"))
        for failure in ("step 12: no", "iphone/other.png: no", "iphone: the run ended", "upload iphone/a.png: no",
                        "iphone/settings.png: step 12: step 7: no"):
            with self.subTest(failure=failure):
                self.assertEqual(found.lines(failure), [])

    def test_a_screen_with_a_finished_step_or_with_steps_that_act_only_fails(self):
        for steps in ([{**PLAIN, "unfinished": True}, STEP], [{**STEP, "unfinished": True}]):
            job = scope.Job({}, "ios", [], inventory(steps=steps))
            self.assertEqual(screenshots_unfinished.Unfinished(job).lines("iphone/settings.png: no"), [])

    def test_a_job_that_names_what_it_draws_spares_nothing(self):
        self.assertEqual(self.unfinished(STEP, options={"screenshot_issue": "AA-1"}).lines("step 7: no"), [])


if __name__ == "__main__":
    unittest.main()
