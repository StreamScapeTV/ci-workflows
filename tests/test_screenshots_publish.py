"""Two jobs that publish into one folder (Agent State NS-55.14), against a storage in memory that obeys ETags."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
sys.path.insert(0, str(ROOT / "tests"))
import screenshots_names as names  # noqa: E402
import screenshots_publish as publish  # noqa: E402
import screenshots_upload as upload  # noqa: E402
from screenshots_bucket import Bucket, UploadError  # noqa: E402
from screenshots_fake import FakeStore  # noqa: E402

CURRENT, PREVIOUS = "screenshots/example/web", "screenshots-previous/example/web"
INDEX = f"{CURRENT}/index.json"
OLD, NEW = ("a" * 40, "2026-12-01T00:00:00Z"), ("b" * 40, "2026-12-02T00:00:00Z")
ENV = {"S3_ENDPOINT": "http://storage.test", "S3_BUCKET": "pictures", "S3_GITHUB_TRANSPORT_ACCESS_KEY": "id",
       "S3_GITHUB_TRANSPORT_SECRET_KEY": "value"}


class Dead(BaseException):
    """The job's machine is gone: no code of the job runs a request again."""


class Job(Bucket):
    """The bucket as one job sees it. ``before(method, key, number)`` runs before each request; ``lose``: the number of
    the write that works and whose answer is lost; ``dies``: from this request on nothing reaches the storage."""

    def __init__(self, store: FakeStore, before=None, lose: int = 0, dies: int = 0) -> None:
        super().__init__(ENV)
        self.store, self.before, self.lose, self.dies, self.count, self.writes, self.sent = store, before, lose, dies, 0, 0, []

    def send(self, method, path, body, headers):
        key = urllib.parse.unquote(path).removeprefix("/pictures/")
        self.count += 1
        if self.dies and self.count >= self.dies:
            raise Dead
        if self.before:
            self.before(method, key, self.count)
        self.sent.append((method, key))
        status, sent, data = self.store.handle(method, key, {k.lower(): v for k, v in headers.items()}, body)
        if method in ("PUT", "DELETE"):
            self.writes += 1
            if self.writes == self.lose:
                return 0, {}, b"ConnectionResetError"
        return status, {k.lower(): v for k, v in sent.items()}, data


def pictures(content: dict) -> dict:
    return {name: publish.Picture(body, names.described(name, [])[0]) for name, body in content.items()}


def run(bucket, content: dict, commit=OLD, whole=False) -> publish.Outcome:
    folder = publish.Folder(bucket, CURRENT, PREVIOUS, {"project": "example", "device": "web"}, *commit)
    drawn = pictures(content)
    return folder.publish(drawn, upload.removals(drawn, set(), whole))


def index_of(store) -> dict:
    return json.loads(store.objects[INDEX])


def truthful(store) -> None:
    """An entry that says what lies in the folder before says it of the object that is there."""
    for name, entry in index_of(store)["pictures"].items():
        if "previous" in entry:
            kept = store.objects[f"{PREVIOUS}/{name}"]
            assert entry["previous"]["sha256"] == hashlib.sha256(kept).hexdigest(), (name, entry, kept)


def interleave(jobs: list, writes_only: bool, switches: int):
    """Run two jobs in every order of their requests (``writes_only``: of their writes), with at most ``switches`` times
    that a job is interrupted. ``jobs``: () -> (store, [callable(before) -> None, ...]). Yields (store, results)."""
    plans = [[]]
    while plans:
        plan = plans.pop()
        store, runs = jobs()
        turn = threading.Condition()
        waiting, done, granted, results, errors = set(), set(), [None], [None, None], []

        def before(number):
            def gate(method, key, count):
                if writes_only and method not in ("PUT", "DELETE"):
                    return
                with turn:
                    waiting.add(number)
                    turn.notify_all()
                    assert turn.wait_for(lambda: granted[0] == number, timeout=10)
                    granted[0] = None
                    waiting.discard(number)
            return gate

        def work(number):
            try:
                results[number] = runs[number](before(number))
            except BaseException as error:  # shown by the caller
                errors.append(error)
            finally:
                with turn:
                    done.add(number)
                    turn.notify_all()

        threads = [threading.Thread(target=work, args=(n,), daemon=True) for n in (0, 1)]
        for thread in threads:
            thread.start()
        taken, last, used = [], None, 0
        while True:
            with turn:
                assert turn.wait_for(lambda: granted[0] is None and len(waiting | done) == 2, timeout=10)
                ready = sorted(waiting)
                if not ready:
                    break
                if len(taken) < len(plan):
                    choice = plan[len(taken)]
                else:
                    choice = last if last in ready else ready[0]
                    for other in ready:
                        if other != choice and (last not in ready or used < switches):
                            plans.append([*taken, other])
                used += last in ready and choice != last
                taken.append(choice)
                last, granted[0] = choice, choice
                turn.notify_all()
        for thread in threads:
            thread.join(10)
        if errors:
            raise AssertionError(f"order {taken}: {errors[0]!r}") from errors[0]
        yield store, results


@mock.patch.object(publish.time, "sleep", lambda seconds: None)
class TwoJobsTests(unittest.TestCase):
    ORDERS = ((True, 99), (False, 3))  # every order of the writes; every request with up to three interruptions

    def check(self, store, order=""):
        """The index can be read, holds no claim, and names exactly what the objects hold."""
        index = index_of(store)
        self.assertNotIn("claims", index, order)
        held = {k.removeprefix(f"{CURRENT}/") for k in store.objects if k.startswith(f"{CURRENT}/") and k != INDEX}
        self.assertEqual(set(index["pictures"]), held, order)
        for name, entry in index["pictures"].items():
            body = store.objects[f"{CURRENT}/{name}"]
            self.assertEqual((entry["sha256"], entry["size"]), (hashlib.sha256(body).hexdigest(), len(body)), name)
        truthful(store)
        return index["pictures"]

    def seeded(self, content: dict):
        store = FakeStore()
        if content:
            run(Job(store), content, ("0" * 40, "2026-11-01T00:00:00Z"))
        return store

    def both(self, seed: dict, first: tuple, second: tuple, orders: int = 10):
        def jobs():
            store = self.seeded(seed)
            return store, [lambda before, a=args: run(Job(store, before), *a) for args in (first, second)]

        for writes_only, switches in self.ORDERS:
            seen = 0
            # The orders are those of two jobs: one picture at a time inside each, so that a run can be replayed.
            with mock.patch.object(publish, "AT_ONCE", 1):
                for store, results in interleave(jobs, writes_only, switches):
                    seen += 1
                    yield store, results
            self.assertGreater(seen, orders)

    def test_the_later_commit_wins_each_picture_and_no_entry_is_lost(self):
        for seed in ({}, {"x.png": b"seed"}):
            with self.subTest(seed=list(seed)):
                for store, _ in self.both(seed, ({"x.png": b"old", "a.png": b"a"}, OLD), ({"x.png": b"new"}, NEW)):
                    entries = self.check(store)
                    self.assertEqual(store.objects[f"{CURRENT}/x.png"], b"new")
                    self.assertEqual(entries["x.png"]["commit"], NEW[0])
                    self.assertEqual(sorted(entries), ["a.png", "x.png"])

    def test_two_jobs_of_one_commit_leave_an_entry_that_fits_its_object(self):
        for store, _ in self.both({"x.png": b"seed"}, ({"x.png": b"one"}, NEW), ({"x.png": b"two"}, NEW)):
            self.assertIn(store.objects[f"{CURRENT}/x.png"], (b"one", b"two"))
            self.check(store)

    def test_a_later_run_of_every_screen_and_an_earlier_run_of_one(self):
        seed = {"x.png": b"seed", "gone.png": b"seed gone"}
        for store, _ in self.both(seed, ({"gone.png": b"old"}, OLD), ({"x.png": b"new"}, NEW, True)):
            entries = self.check(store)
            self.assertEqual(store.objects[f"{CURRENT}/x.png"], b"new")
            # An earlier job that starts after the later run has ended finds no trace of the removal and draws it again.
            self.assertLessEqual(entries.get("gone.png", {}).get("commit", OLD[0]), OLD[0])

    def test_an_earlier_run_of_every_screen_never_takes_away_what_a_later_one_wrote(self):
        seed = {"x.png": b"seed", "y.png": b"seed y"}
        for store, results in self.both(seed, ({"x.png": b"old"}, OLD, True), ({"y.png": b"new"}, NEW)):
            self.check(store)
            if store.objects.get(f"{CURRENT}/y.png") != b"new":
                # Without a conditional delete: the later job fell into the moment before the delete. It is said.
                self.assertNotIn(f"{CURRENT}/y.png", store.objects)
                self.assertEqual(results[0].lost, ["y.png"])

    def test_the_older_commit_that_finishes_last_changes_nothing(self):
        store = self.seeded({"x.png": b"seed"})

        def overtaken(method, key, count):
            if method == "PUT" and key == f"{CURRENT}/x.png" and b"new" != store.objects[key]:
                run(Job(store), {"x.png": b"new"}, NEW)

        outcome = run(Job(store, overtaken), {"x.png": b"old"}, OLD)
        self.assertEqual((outcome.later, outcome.uploaded), (["x.png"], []))
        self.assertEqual(store.objects[f"{CURRENT}/x.png"], b"new")
        self.assertEqual(self.check(store)["x.png"]["commit"], NEW[0])

    def test_a_job_that_dies_at_any_step_leaves_a_readable_index_the_next_job_repairs(self):
        seed = {"x.png": b"seed", "gone.png": b"g"}
        content = {"x.png": b"dead", "n.png": b"n"}
        whole = Job(self.seeded(seed))
        run(whole, content, NEW, True)
        for step in range(1, whole.count + 1):
            with self.subTest(step=step, request=whole.sent[step - 1]):
                store = self.seeded(seed)
                with self.assertRaises(Dead):
                    run(Job(store, dies=step), content, NEW, True)
                left = index_of(store)
                # An earlier commit keeps off what the dead job had claimed.
                earlier = Job(store)
                outcome = run(earlier, {"x.png": b"earlier"}, OLD)
                if "x.png" in left.get("claims", {}) or left["pictures"]["x.png"]["commit"] == NEW[0]:
                    self.assertEqual(outcome.later, ["x.png"])
                run(Job(store), {"x.png": b"next", "n.png": b"n2"}, NEW, True)
                self.assertEqual(sorted(self.check(store)), ["n.png", "x.png"])
                self.assertEqual(store.objects[f"{CURRENT}/x.png"], b"next")

    def test_a_lost_answer_after_a_write_that_worked(self):
        seed, content = {"x.png": b"seed", "gone.png": b"g"}, {"x.png": b"two", "n.png": b"n"}
        whole = Job(self.seeded(seed))
        run(whole, content, NEW, True)
        for number in range(1, whole.writes + 1):
            with self.subTest(write=number), mock.patch("screenshots_bucket.time.sleep"):
                store = self.seeded(seed)
                outcome = run(Job(store, lose=number), content, NEW, True)
                self.assertEqual((outcome.uploaded, outcome.failed), (["n.png", "x.png"], {}))
                self.assertEqual(sorted(self.check(store)), ["n.png", "x.png"])
                self.assertNotIn(f"{CURRENT}/gone.png", store.objects)
                self.assertEqual(store.objects[f"{PREVIOUS}/x.png"], b"seed")

    def test_a_picture_that_is_gone_before_the_write_with_if_match_is_written(self):
        store = self.seeded({"x.png": b"seed"})

        def removed(method, key, count):
            if method == "PUT" and key == f"{CURRENT}/x.png" and count < 8:
                store.objects.pop(key, None)

        outcome = run(Job(store, removed), {"x.png": b"two"}, NEW)
        self.assertEqual(outcome.uploaded, ["x.png"])
        self.check(store)

    def test_a_failed_picture_is_named_and_the_others_are_uploaded_and_nothing_is_removed(self):
        store = self.seeded({"a.png": b"a", "gone.png": b"g"})
        store.broken = "web/a.png"
        outcome = run(Job(store), {"a.png": b"a2", "b.png": b"b"}, NEW, True)
        self.assertEqual((outcome.uploaded, list(outcome.failed)), (["b.png"], ["a.png"]))
        entries = self.check(store)
        self.assertEqual(sorted(entries), ["a.png", "b.png", "gone.png"])
        self.assertEqual(entries["a.png"]["commit"], "0" * 40)

    def test_pictures_go_at_once_and_failures_are_named_in_the_order_of_the_pictures(self):
        store = self.seeded({"x.png": b"one"})
        store.broken_folder = f"{CURRENT}/f/"
        together, second_failed = threading.Barrier(2, timeout=10), threading.Event()

        def gate(method, key, count):
            if method == "PUT" and key.startswith(f"{CURRENT}/f/"):
                together.wait()  # one at a time would never pass
                if key.endswith("a.png"):
                    second_failed.wait(10)  # the first by name fails last
                else:
                    second_failed.set()

        outcome = run(Job(store, gate), {"f/b.png": b"b", "f/a.png": b"a"}, NEW)
        self.assertEqual(list(outcome.failed), ["f/a.png", "f/b.png"])

    def test_an_entry_says_what_lies_in_the_folder_before(self):
        store = self.seeded({"x.png": b"one"})
        first = index_of(store)["pictures"]["x.png"]
        self.assertNotIn("previous", first)
        run(Job(store), {"x.png": b"two"}, OLD)
        truthful(store)
        self.assertEqual(index_of(store)["pictures"]["x.png"]["previous"],
                         {f: first[f] for f in ("sha256", "commit", "at")})

    def test_a_run_that_changed_nothing_keeps_the_picture_before_and_one_that_did_replaces_it(self):
        store = self.seeded({"x.png": b"one"})
        run(Job(store), {"x.png": b"two"}, OLD)
        before = index_of(store)["pictures"]["x.png"]["previous"]
        job = Job(store)
        outcome = run(job, {"x.png": b"two"}, NEW)
        self.assertEqual((outcome.uploaded, outcome.later), (["x.png"], []))
        self.assertEqual([(m, k) for m, k in job.sent if m == "PUT" and k != INDEX], [])  # no upload and no copy
        entry = self.check(store)["x.png"]
        self.assertEqual((entry["commit"], entry["committed_at"], entry["previous"]), (*NEW, before))
        self.assertEqual(store.objects[f"{PREVIOUS}/x.png"], b"one")
        run(Job(store), {"x.png": b"three"}, NEW)
        self.assertEqual(self.check(store)["x.png"]["previous"]["sha256"], entry["sha256"])
        self.assertEqual(store.objects[f"{PREVIOUS}/x.png"], b"two")

    def test_the_same_bytes_of_an_earlier_commit_do_not_replace_a_later_entry(self):
        store = self.seeded({"x.png": b"one"})
        run(Job(store), {"x.png": b"two"}, NEW)
        entry = index_of(store)["pictures"]["x.png"]
        self.assertEqual(run(Job(store), {"x.png": b"two"}, OLD).later, ["x.png"])
        self.assertEqual(index_of(store)["pictures"]["x.png"], entry)

    def test_a_dead_jobs_claim_does_not_lose_what_lies_in_the_folder_before(self):
        store = self.seeded({"x.png": b"one"})
        run(Job(store), {"x.png": b"two"}, OLD)
        with self.assertRaises(Dead):
            run(Job(store, dies=4), {"x.png": b"two"}, NEW)  # after its claim
        self.assertIn("claims", index_of(store))
        run(Job(store), {"x.png": b"two"}, NEW)
        self.assertEqual(self.check(store)["x.png"]["previous"]["sha256"], hashlib.sha256(b"one").hexdigest())

    def test_two_jobs_with_the_bytes_that_lie_there(self):
        for first, second in ((b"seed", b"seed"), (b"old", b"seed"), (b"seed", b"new")):
            with self.subTest(first=first, second=second):
                for store, _ in self.both({"x.png": b"seed"}, ({"x.png": first}, OLD), ({"x.png": second}, NEW), orders=5):
                    entry = self.check(store)["x.png"]
                    self.assertEqual(store.objects[f"{CURRENT}/x.png"], second)
                    self.assertEqual(entry["commit"], NEW[0])

    def test_an_object_that_is_removed_before_the_end_of_an_unchanged_run_is_written_again(self):
        store = self.seeded({"x.png": b"one"})
        run(Job(store), {"x.png": b"two"}, OLD)

        def removed(method, key, count):
            if (method, count) == ("HEAD", 7):  # the HEAD of the end
                store.objects.pop(key, None)

        outcome = run(Job(store, removed), {"x.png": b"two"}, NEW)
        self.assertEqual(outcome.uploaded, ["x.png"])
        self.assertEqual(self.check(store)["x.png"]["commit"], NEW[0])
        self.assertEqual(store.objects[f"{CURRENT}/x.png"], b"two")

    def test_a_job_that_dies_or_breaks_off_never_leaves_a_wrong_previous(self):
        for dies in range(1, 40):
            store = self.seeded({"x.png": b"one", "y.png": b"y"})
            run(Job(store), {"x.png": b"two", "y.png": b"y2"}, OLD)
            try:
                run(Job(store, dies=dies), {"x.png": b"three"}, NEW, whole=True)
            except (Dead, UploadError):
                pass
            truthful(store)
        store = self.seeded({"x.png": b"one"})
        run(Job(store), {"x.png": b"two"}, OLD)

        class OnlyCurrent(Job):  # the write of the picture fails after the copy
            def send(self, method, path, body, headers):
                if method == "PUT" and path.endswith(f"/{CURRENT}/x.png"):
                    return 400, {}, b"<Error><Code>IncompleteBody</Code></Error>"
                return super().send(method, path, body, headers)

        self.assertTrue(run(OnlyCurrent(store), {"x.png": b"three"}, NEW).failed)
        self.assertEqual(store.objects[f"{PREVIOUS}/x.png"], b"two")
        self.assertNotIn("previous", index_of(store)["pictures"]["x.png"])

    def test_a_picture_that_is_not_the_one_of_its_entry_leaves_previous_out(self):
        store = self.seeded({"x.png": b"one"})
        store.objects[f"{CURRENT}/x.png"], store.meta[f"{CURRENT}/x.png"] = b"other", {}
        run(Job(store), {"x.png": b"two"}, NEW)
        self.assertNotIn("previous", index_of(store)["pictures"]["x.png"])

    def test_no_picture_is_downloaded_and_an_old_entry_is_replaced(self):
        store = FakeStore({INDEX: json.dumps({"pictures": {"x.png": {"commit": "unknown", "at": "2026-01-01T00:00:00Z"},
                                                           "o.png": {"commit": "c", "at": "x"}}}).encode(),
                           f"{CURRENT}/x.png": b"before", f"{CURRENT}/o.png": b"o"})
        job = Job(store)
        run(job, {"x.png": b"x", "n.png": b"n"}, OLD)
        self.assertEqual([k for m, k in job.sent if m == "GET" and k != INDEX], [])
        entries = index_of(store)["pictures"]
        self.assertEqual(entries["o.png"], {"commit": "c", "at": "x"})
        self.assertEqual(store.objects[f"{PREVIOUS}/x.png"], b"before")
        entry = entries["x.png"]
        self.assertEqual({k: entry[k] for k in ("commit", "committed_at", "size", "route", "state", "step", "action",
                                                "appearance")},
                         {"commit": OLD[0], "committed_at": OLD[1], "size": 1, "route": "/x", "state": None, "step": None,
                          "action": "page", "appearance": "light"})
        self.assertEqual((entry["sha256"], entry["uploaded"]), (hashlib.sha256(b"x").hexdigest(), entry["at"]))

    def test_an_index_that_is_refused_and_exists_is_never_written_over(self):
        store = self.seeded({"x.png": b"seed"})
        before = dict(store.objects)

        class Refused(Job):
            def send(self, method, path, body, headers):
                if method == "GET":
                    return 403, {}, b"<Error><Code>AccessDenied</Code></Error>"
                return super().send(method, path, body, headers)

        with self.assertRaisesRegex(UploadError, "GET .*index.json: 403 AccessDenied"):
            run(Refused(store), {"x.png": b"two"}, NEW)
        self.assertEqual(store.objects, before)


@mock.patch.object(names, "NAMES_OF_NS_55_3", True)
class SwitchedNamesTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)

    def upload(self, files: dict, commit=NEW, whole=False, steps=()):
        out = Path(tempfile.mkdtemp(dir=self.work))
        for name, content in files.items():
            (out / "web" / name).parent.mkdir(parents=True, exist_ok=True)
            (out / "web" / name).write_bytes(content)
        said = io.StringIO()
        with mock.patch.object(upload, "Bucket", lambda environ: Job(self.store)), contextlib.redirect_stdout(said):
            upload.upload(out, "example", commit[0], whole, ENV, committed_at=commit[1], steps=list(steps))
        return said.getvalue()

    def test_a_picture_gets_its_name_and_the_one_of_its_old_name_moves_to_the_folder_before(self):
        self.store.objects.update({INDEX: b'{"pictures": {"a/b.png": {"commit": "c", "at": "x"}, "other.png": {}}}',
                                   f"{CURRENT}/a/b.png": b"of before", f"{CURRENT}/other.png": b"o"})
        self.upload({"a/b.png": b"new", "a_b@dark.png": b"dark"})
        entries = index_of(self.store)["pictures"]
        self.assertEqual(sorted(entries), ["a/b/a_b__page.png", "a_b/a~b__page__dark.png", "other.png"])
        self.assertEqual(self.store.objects[f"{PREVIOUS}/a/b.png"], b"of before")
        self.assertNotIn(f"{CURRENT}/a/b.png", self.store.objects)

    def test_a_step_without_shots_has_its_number_in_the_name(self):
        self.upload({"a.png": b"a"}, steps=[{"step": 412, "route": "/a"}])
        self.assertEqual(list(index_of(self.store)["pictures"]), ["a/a__page__step-412.png"])

    def test_a_steps_picture_replaces_the_one_without_a_step_and_no_other(self):
        self.upload({"a.png": b"old", "a@dark.png": b"old dark"})
        self.upload({"a.png": b"other step"}, steps=[{"step": 9, "route": "/a"}])
        self.store.objects[INDEX] = json.dumps({"pictures": {
            **index_of(self.store)["pictures"], "a/a__page.png": {"commit": OLD[0], "committed_at": OLD[1]},
            "a/a__page__walk.png": {}}}).encode()
        self.store.objects.update({f"{CURRENT}/a/a__page.png": b"old", f"{CURRENT}/a/a__page__walk.png": b"walker"})
        self.upload({"a.png": b"new"}, steps=[{"step": 412, "route": "/a"}])
        self.assertEqual(sorted(index_of(self.store)["pictures"]), [
            "a/a__page__dark.png", "a/a__page__step-412.png", "a/a__page__step-9.png", "a/a__page__walk.png"])
        self.assertEqual(self.store.objects[f"{PREVIOUS}/a/a__page.png"], b"old")
        self.assertNotIn(f"{CURRENT}/a/a__page.png", self.store.objects)

    def test_a_picture_several_steps_share_belongs_to_none_and_their_copies_go(self):
        self.upload({"a.png": b"old"}, steps=[{"step": 9, "route": "/a"}])
        said = self.upload({"a.png": b"new"}, steps=[{"step": 9, "route": "/a"}, {"step": 412, "route": "/a"}])
        self.assertEqual(list(index_of(self.store)["pictures"]), ["a/a__page.png"])
        self.assertIn("steps 9, 412", said)

    def test_a_step_with_a_shot_called_page_leaves_the_plain_picture_of_its_route(self):
        self.upload({"a.png": b"plain"})
        self.upload({"a@412-page.png": b"shot"}, steps=[{"step": 412, "route": "/a", "actions": [{"do": "shot", "name": "page"}]}])
        self.assertEqual(sorted(index_of(self.store)["pictures"]), ["a/a__page.png", "a/a__page__step-412.png"])

    def test_two_pictures_with_one_name_or_another_picture_in_the_index_stop_before_any_write(self):
        with self.assertRaisesRegex(UploadError, "web/a.png and web/a@light.png|web/a@light.png and web/a.png"):
            self.upload({"a.png": b"one", "a@light.png": b"two"})
        self.assertEqual(self.store.objects, {})
        self.store.objects[INDEX] = b'{"pictures": {"a/a__page.png": {"route": "/other"}}}'
        with self.assertRaisesRegex(UploadError, "a/a__page.png is in the index with another route \\(/other\\)"):
            self.upload({"a.png": b"one"})
        self.assertEqual(list(self.store.objects), [INDEX])

    def test_a_cut_name_is_said_in_the_log(self):
        route = "/".join(["segment"] * 40)
        self.assertIn("is cut", self.upload({f"{route}.png": b"x"}))


if __name__ == "__main__":
    unittest.main()
