"""The pictures of a finalized issue (Agent State NS-55.19): placed into the folder of the project, the folder of the
issue gone with its index last, run again after a break-off, against the stand-in of the bucket."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "tests"))
import screenshots_finalize as finalize  # noqa: E402
import screenshots_publish as publish  # noqa: E402
from screenshots_fake import FakeStore  # noqa: E402
from test_screenshots_publish import Dead, Job  # noqa: E402

HEAD, OLDER, LATER = "c" * 40, "a" * 40, "e" * 40
MERGE_A, MERGE_B = "1" * 40, "2" * 40
T0, T1, T2, T3 = ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z")
CLOSED = "2099-01-01T00:00:00+00:00"  # every picture of these tests was drawn before the issue was closed
ISSUE = "screenshots/example/issues/EX#1/iphone"
MAIN = "screenshots/example/iphone"
BEFORE = "screenshots-previous/example/iphone"
ONE, TWO = "reports/reports__page.png", "reports/reports__open_list.png"


def facts(name: str) -> dict:
    return {"route": "/reports", "state": None, "step": None, "action": name.split("__")[1][:-4], "appearance": "light"}


def draw(store, folder: str, contents: dict, commit: str, at: str) -> None:
    """A screenshots job that published these pictures."""
    previous = f"{folder}/previous" if "/issues/" in folder else folder.replace("screenshots/", "screenshots-previous/", 1)
    job = publish.Folder(Job(store), folder, previous, {"project": "example", "device": "iphone"}, commit, at)
    job.publish({n: publish.Picture(b, facts(n)) for n, b in contents.items()}, lambda _i: [])


def run(store, issue="EX#1", head=HEAD, commit=MERGE_A, at=T2, closed=CLOSED, bucket=None) -> dict:
    job = {"project": "example", "issue": issue, "closed_at": closed, "head": head, "commit": commit,
           "committed_at": at if commit else ""}
    with mock.patch.object(finalize.upload, "Bucket", lambda _environ: bucket or Job(store)):
        return finalize.work(job, {})


def index(store, folder: str) -> dict:
    return json.loads(store.objects[f"{folder}/index.json"])["pictures"]


def left(store) -> list:
    return sorted(k for k in store.objects if k.startswith("screenshots/example/issues/"))


class Breaks(Job):
    """A machine that is gone from its write number ``after`` on."""

    def __init__(self, store, after: int) -> None:
        super().__init__(store)
        self.after, self.changes = after, 0

    def send(self, method, path, body, headers):
        self.changes += method in ("PUT", "DELETE")
        if self.changes >= self.after:
            raise Dead
        return super().send(method, path, body, headers)


class FinalizeTests(unittest.TestCase):
    def test_new_and_replaced_pictures_are_placed_and_the_folder_goes(self):
        store = FakeStore()
        draw(store, MAIN, {ONE: b"before"}, OLDER, T0)
        draw(store, ISSUE, {ONE: b"first try"}, OLDER, T0)
        draw(store, ISSUE, {ONE: b"candidate", TWO: b"new screen"}, HEAD, T1)
        out = run(store)
        self.assertEqual((out["placed"], out["removed"], out["failed"]), (2, 2, []))
        self.assertEqual((store.objects[f"{MAIN}/{ONE}"], store.objects[f"{MAIN}/{TWO}"]), (b"candidate", b"new screen"))
        self.assertEqual(store.objects[f"{BEFORE}/{ONE}"], b"before")
        entry = index(store, MAIN)[ONE]
        self.assertEqual((entry["commit"], entry["committed_at"], entry["route"]), (MERGE_A, T2, "/reports"))
        self.assertEqual(left(store), [])

    def test_without_a_merge_nothing_is_placed_and_the_folder_goes(self):
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        out = run(store, commit="")
        self.assertEqual((out["placed"], out["failed"]), (0, []))
        self.assertEqual(left(store), [])
        self.assertNotIn(f"{MAIN}/{ONE}", store.objects)

    def test_pictures_of_an_earlier_candidate_are_not_placed(self):
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"first try"}, OLDER, T0)
        self.assertEqual(run(store)["placed"], 0)
        self.assertNotIn(f"{MAIN}/{ONE}", store.objects)
        self.assertEqual(left(store), [])

    def test_two_issues_on_one_screen_in_both_orders_keep_the_later_merge(self):
        other = ISSUE.replace("EX#1", "EX#2")
        first, second = ("EX#1", MERGE_A, T2), ("EX#2", MERGE_B, T3)
        for order in ((first, second), (second, first)):
            store = FakeStore()
            draw(store, ISSUE, {ONE: b"first"}, HEAD, T1)
            draw(store, other, {ONE: b"second"}, HEAD, T1)
            for issue, commit, at in order:
                self.assertEqual(run(store, issue, commit=commit, at=at)["failed"], [])
            self.assertEqual(store.objects[f"{MAIN}/{ONE}"], b"second", order)
            self.assertEqual(left(store), [])

    def test_a_later_picture_of_the_integration_branch_is_not_replaced(self):
        store = FakeStore()
        draw(store, MAIN, {ONE: b"of a later commit"}, LATER, T3)
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        out = run(store)
        self.assertEqual((out["placed"], out["removed"], out["failed"]), (0, 1, []))
        self.assertEqual(store.objects[f"{MAIN}/{ONE}"], b"of a later commit")
        self.assertEqual(left(store), [])

    def test_a_job_that_breaks_off_anywhere_runs_again_and_does_nothing_twice(self):
        for after in range(1, 30):
            store = FakeStore()
            draw(store, MAIN, {ONE: b"before", TWO: b"before two"}, OLDER, T0)
            draw(store, ISSUE, {ONE: b"candidate", TWO: b"candidate two"}, HEAD, T1)
            try:
                run(store, bucket=Breaks(store, after))
            except Dead:
                pass
            self.assertEqual(run(store)["failed"], [], after)
            self.assertEqual((store.objects[f"{MAIN}/{ONE}"], store.objects[f"{MAIN}/{TWO}"]),
                             (b"candidate", b"candidate two"), after)
            self.assertEqual((store.objects[f"{BEFORE}/{ONE}"], store.objects[f"{BEFORE}/{TWO}"]),
                             (b"before", b"before two"), after)
            self.assertEqual(left(store), [], after)

    def test_a_picture_that_cannot_be_placed_stays_and_the_job_says_so(self):
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        store.broken_folder = f"{MAIN}/reports/"
        self.assertEqual(len(run(store)["failed"]), 1)
        self.assertIn(f"{ISSUE}/{ONE}", store.objects)
        self.assertIn(f"{ISSUE}/index.json", store.objects)
        store.broken_folder = ""
        self.assertEqual(run(store)["failed"], [])
        self.assertEqual(left(store), [])

    def test_a_picture_drawn_after_the_issue_was_opened_again_stays(self):
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        draw(store, ISSUE, {TWO: b"after it was opened again"}, LATER, T3)
        self.assertEqual(run(store, closed="2000-01-01T00:00:00+00:00")["failed"], [])
        self.assertEqual(store.objects[f"{MAIN}/{ONE}"], b"candidate")
        self.assertEqual(left(store), [f"{ISSUE}/index.json", f"{ISSUE}/{TWO}"])
        self.assertEqual(list(index(store, ISSUE)), [TWO])

    def test_an_issue_without_a_folder_and_a_bucket_out_of_reach(self):
        self.assertEqual(run(FakeStore())["removed"], 0)
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        store.refuse = "InternalError"
        with mock.patch("screenshots_bucket.time.sleep"):
            self.assertTrue(run(store)["failed"])
        self.assertIn(f"{ISSUE}/{ONE}", store.objects)

    def test_a_drawing_job_that_died_before_its_entries_loses_no_picture_of_the_candidate(self):
        # Gone after the picture was written: a claim alone (3rd write), and a claim over an older entry (4th).
        for older, after in ((False, 3), (True, 4)):
            store = FakeStore()
            if older:
                draw(store, ISSUE, {ONE: b"first try"}, OLDER, T0)
            job = publish.Folder(Breaks(store, after), ISSUE, f"{ISSUE}/previous", {}, HEAD, T1)
            with self.assertRaises(Dead):
                job.publish({ONE: publish.Picture(b"candidate", facts(ONE))}, lambda _i: [])
            self.assertEqual(store.objects[f"{ISSUE}/{ONE}"], b"candidate")
            self.assertEqual(run(store)["failed"], [], older)
            self.assertEqual(store.objects.get(f"{MAIN}/{ONE}"), b"candidate", older)
            entry = index(store, MAIN)[ONE]
            self.assertEqual((entry["route"], entry["action"], entry["appearance"]), ("/reports", "page", "light"))
            self.assertEqual(left(store), [], older)

    def test_an_earlier_candidates_picture_a_dead_job_never_wrote_over_is_not_placed(self):
        store = FakeStore()
        draw(store, ISSUE, {ONE: b"first try"}, OLDER, T0)
        job = publish.Folder(Breaks(store, 3), ISSUE, f"{ISSUE}/previous", {}, HEAD, T1)  # gone before its write of the picture
        with self.assertRaises(Dead):
            job.publish({ONE: publish.Picture(b"candidate", facts(ONE))}, lambda _i: [])
        self.assertEqual(store.objects[f"{ISSUE}/{ONE}"], b"first try")
        self.assertEqual(run(store)["failed"], [])
        self.assertNotIn(f"{MAIN}/{ONE}", store.objects)
        self.assertEqual(left(store), [])

    def test_a_picture_of_an_unknown_build_is_the_earliest(self):
        store = FakeStore()
        draw(store, MAIN, {ONE: b"walker"}, "unknown", "")
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        self.assertEqual(run(store)["failed"], [])
        self.assertEqual(store.objects[f"{MAIN}/{ONE}"], b"candidate")

    def test_a_claimed_picture_whose_facts_its_name_does_not_give_stays_and_the_job_says_so(self):
        store, name = FakeStore(), "reports/other.png"
        claim = {"commit": HEAD, "committed_at": T1, "by": "gone"}
        publish.Folder(Job(store), ISSUE, f"{ISSUE}/previous", {}, HEAD, T1).change(lambda i: i["claims"].update({name: claim}))
        store.objects[f"{ISSUE}/{name}"] = b"candidate"
        self.assertEqual(len(run(store)["failed"]), 1)
        self.assertIn(f"{ISSUE}/{name}", store.objects)
        self.assertIn(f"{ISSUE}/index.json", store.objects)

    def test_an_old_entry_without_a_commit_time_is_later_when_it_was_drawn_after_the_merge(self):
        for at, kept in ((T3, b"newer"), (T0, b"candidate")):
            store = FakeStore()
            draw(store, MAIN, {ONE: b"newer"}, LATER, T3)

            def old(index_, at=at):
                index_["pictures"][ONE].pop("committed_at")
                index_["pictures"][ONE]["at"] = at

            publish.Folder(Job(store), MAIN, BEFORE, {}, LATER, T3).change(old)
            draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
            self.assertEqual(run(store, at=T2)["failed"], [], at)
            self.assertEqual(store.objects[f"{MAIN}/{ONE}"], kept, at)
            self.assertEqual(left(store), [], at)

    def test_no_key_outside_the_folder_of_the_issue_is_ever_deleted(self):
        store = FakeStore()
        draw(store, MAIN, {ONE: b"keep"}, OLDER, T0)
        for issue in ("", "..", "a/b"):
            with self.assertRaises(finalize.upload.UploadError):
                run(store, issue=issue)
        draw(store, ISSUE, {ONE: b"candidate"}, HEAD, T1)
        run(store)
        deleted = [k for m, k in store.requests if m == "DELETE"]
        self.assertTrue(deleted)
        self.assertEqual([k for k in deleted if not k.startswith("screenshots/example/issues/EX#1/")], [])


if __name__ == "__main__":
    unittest.main()
