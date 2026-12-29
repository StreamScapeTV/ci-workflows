"""The picture of a passed walk step is the project's picture (Agent State NS-55.3 and 55.11): walks, CI runs and
finalizing against the stand-in of the bucket."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "tests"))
import screenshots_files as files  # noqa: E402
import screenshots_finalize as finalize  # noqa: E402
import screenshots_scope as scope  # noqa: E402
import screenshots_upload as upload  # noqa: E402
from screenshots_fake import FakeStore  # noqa: E402
from test_screenshots_publish import ENV, Job  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"
FIRST, SECOND, THIRD = (("a" * 40, "2026-12-01T00:00:00Z"), ("b" * 40, "2026-12-02T00:00:00Z"),
                        ("c" * 40, "2026-12-03T00:00:00Z"))
MAIN, BEFORE = "screenshots/example/iphone", "screenshots-previous/example/iphone"
NAME = "reports/reports__open_list__step-7.png"
PROOF = "reports/reports__open_list__step-7__walk.png"


def step(number: int, shot: str | None = "open_list") -> dict:
    return {"step": number, "route": "/reports", "actions": [{"do": "shot", "name": shot}] if shot else []}


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        patch = mock.patch.object(upload, "Bucket", lambda _environ: Job(self.store))
        patch.start()
        self.addCleanup(patch.stop)

    def walk(self, content: bytes, passed: bool, commit=SECOND, issue="", **facts) -> dict:
        """One picture of a walker, of step 7 unless ``facts`` say else."""
        path = self.work / "shot.png"
        path.write_bytes(PNG + content)
        item = {"id": 1, "path": str(path), "sha256": hashlib.sha256(PNG + content).hexdigest(), "device": "iphone",
                "route": "/reports", "step": 7, "action": "open_list", "appearance": "light", "takes_place": passed,
                "commit": commit[0], "committed_at": commit[1], **facts}
        return files.work({"project": "example", "issue": issue, "files": [item]}, {})["results"][0]

    def draw(self, content: dict, commit=FIRST, whole=False) -> None:
        """A CI run that drew these files of steps 7 and 8."""
        out = Path(tempfile.mkdtemp(dir=self.work))
        for name, body in content.items():
            (out / "iphone").mkdir(exist_ok=True)
            (out / "iphone" / name).write_bytes(body)
        with contextlib.redirect_stdout(io.StringIO()):
            upload.upload(out, "example", commit[0], whole, ENV, committed_at=commit[1], steps=[step(7), step(8)])

    def entries(self, folder: str = MAIN) -> dict:
        return json.loads(self.store.objects[f"{folder}/index.json"])["pictures"]

    def holds(self, name: str, folder: str = MAIN) -> bytes:
        return self.store.objects[f"{folder}/{name}"]

    def test_a_passed_step_over_a_picture_of_ci_and_ci_over_that_of_a_walk(self):
        self.draw({"reports@7-open_list.png": b"ci"})
        self.assertEqual(self.entries()[NAME]["source"], "ci")
        self.assertEqual(self.walk(b"walk", True)["key"], f"{MAIN}/{NAME}")
        self.assertEqual((self.holds(NAME), self.holds(NAME, BEFORE)), (PNG + b"walk", b"ci"))
        self.assertEqual(self.entries()[NAME]["source"], "walk")
        self.draw({"reports@7-open_list.png": b"ci again"}, THIRD)
        self.assertEqual((self.holds(NAME), self.holds(NAME, BEFORE)), (b"ci again", PNG + b"walk"))
        self.assertEqual(self.entries()[NAME]["source"], "ci")

    def test_failed_then_passed(self):
        self.draw({"reports@7-open_list.png": b"ci"})
        self.walk(b"failed", False)
        self.assertEqual((self.holds(NAME), self.holds(PROOF)), (b"ci", PNG + b"failed"))
        self.walk(b"other step", False, step=8)
        self.walk(b"passed", True, THIRD)
        self.assertEqual((self.holds(NAME), self.holds(PROOF, BEFORE)), (PNG + b"passed", PNG + b"failed"))
        self.assertEqual(sorted(self.entries()), [NAME, PROOF.replace("step-7", "step-8")])
        self.assertNotIn(f"{MAIN}/{PROOF}", self.store.objects)

    def test_a_failure_of_a_later_commit_stays(self):
        self.walk(b"failed", False, THIRD)
        self.walk(b"passed", True, SECOND)
        self.assertEqual(sorted(self.entries()), [NAME, PROOF])

    def test_a_passed_picture_that_lost_or_was_not_written_leaves_the_failure(self):
        self.draw({"reports@7-open_list.png": b"later"}, THIRD)
        self.walk(b"failed", False, FIRST)
        self.assertTrue(self.walk(b"passed", True, SECOND)["newer"])
        self.assertEqual(sorted(self.entries()), [NAME, PROOF])
        self.store.broken = "step-7.png"
        self.assertFalse(self.walk(b"refused", True, THIRD)["ok"])
        self.assertEqual(self.holds(PROOF), PNG + b"failed")

    def test_a_passed_picture_without_a_route_is_refused(self):
        result = self.walk(b"passed", True, route="")
        self.assertFalse(result["ok"])
        self.assertIn("_no-route/_no-route__open_list__step-7.png", result["why"])
        self.assertEqual(self.store.objects, {})

    def test_missing_counts_the_pictures_of_passed_steps_only(self):
        self.walk(b"seven", True)
        self.walk(b"eight", False, step=8)
        self.walk(b"nine", True, step=9, action="page")
        job = scope.Job({"scope": "missing"}, "ios", [], {
            "devices": ["iphone"], "appearances": ["light"], "routes": [{"route": "/reports", "devices": ["iphone"]}],
            "steps": [step(7), step(8), step(9, None)]})
        calls = scope.plan(job, lambda _device: self.entries())
        self.assertEqual([(c.routes, [s["step"] for s in c.steps or []]) for c in calls], [([], [8])])

    def test_a_whole_run_replaces_the_walk_picture_it_draws_and_keeps_the_one_it_cannot(self):
        self.walk(b"seven", True, FIRST)
        self.walk(b"eight", True, FIRST, step=8)
        self.draw({"reports@7-open_list.png": b"ci", "gone.png": b"gone"}, SECOND)
        self.draw({"reports@7-open_list.png": b"ci"}, THIRD, whole=True)
        eight = NAME.replace("step-7", "step-8")
        self.assertEqual(sorted(self.entries()), [NAME, eight])
        self.assertEqual((self.holds(NAME), self.holds(eight)), (b"ci", PNG + b"eight"))

    def test_finalizing_keeps_the_source_and_removes_the_failure_of_before(self):
        folder = "screenshots/example/issues/EX#1/iphone"
        self.walk(b"failed", False, FIRST)
        self.walk(b"passed", True, SECOND, issue="EX#1")
        job = {"project": "example", "issue": "EX#1", "closed_at": "2099-01-01T00:00:00Z", "head": SECOND[0],
               "commit": THIRD[0], "committed_at": THIRD[1]}
        self.assertEqual(finalize.work(job, {})["failed"], [])
        self.assertEqual({n: e["source"] for n, e in self.entries().items()}, {NAME: "walk"})
        self.assertEqual(self.holds(PROOF, BEFORE), PNG + b"failed")
        self.assertNotIn(f"{folder}/index.json", self.store.objects)


if __name__ == "__main__":
    unittest.main()
