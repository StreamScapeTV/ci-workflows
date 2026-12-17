"""The verification list of feature-specs/release.md, against shallow disposable local repositories.

Each case runs the real version script and real Git, including the atomic push, against a local bare remote.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from scripts.ci import prepare_release as release


def git(directory, *args):
    return subprocess.check_output(["git", "-C", str(directory), *args], stderr=subprocess.DEVNULL).decode().strip()


SCRIPT = "#!/bin/sh\n[ \"$1\" = --version ] && [ \"$3\" = --build-number ]\nprintf '%s\\n' \"$2\" > VERSION\n"


class ReleasePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.remote = self.root / "remote.git"
        self.work = self.root / "author"
        git(self.root, "init", "--bare", "-b", "main", str(self.remote))
        git(self.root, "init", "-b", "main", str(self.work))
        git(self.work, "config", "user.name", "Test")
        git(self.work, "config", "user.email", "test@example.invalid")
        (self.work / "VERSION").write_text("1.0.0\n")
        (self.work / ".ci").mkdir()
        self.script = self.work / ".ci/set-version.sh"
        self.script.write_text(SCRIPT)
        self.script.chmod(0o755)
        self.commit("initial")
        self.commit("second", empty=True)
        git(self.work, "remote", "add", "origin", str(self.remote))
        git(self.work, "push", "origin", "main")
        self.source = git(self.work, "rev-parse", "HEAD")

    def commit(self, message, empty=False):
        git(self.work, "add", ".")
        git(self.work, "commit", *(["--allow-empty"] if empty else []), "-m", message)
        return git(self.work, "rev-parse", "HEAD")

    def concurrent_push(self):
        sha = self.commit("concurrent", empty=True)
        git(self.work, "push", "origin", "main")
        return sha

    def checkout(self, sha=None):
        """A new depth-one checkout of the authorized commit, as each workflow run gets."""
        directory = Path(tempfile.mkdtemp(dir=self.root))
        git(directory, "init", "-b", "scratch")
        git(directory, "remote", "add", "origin", self.remote.as_uri())
        git(directory, "fetch", "--depth=1", "--no-tags", "origin", sha or self.source)
        git(directory, "checkout", "--detach", "FETCH_HEAD")
        self.assertEqual(git(directory, "rev-list", "--count", "HEAD"), "1")
        return directory

    def reservation(self, version="1.0.1", **changes):
        record = dict(id=str(uuid.uuid4()), branch="main", source=self.source, tip=self.source,
                      version=version, build=0, existing=False)
        record.update(changes)
        return release.Reservation.parse(json.dumps(record), "Owner/repo", version)

    def publish(self, directory, reservation):
        return release.publish(directory, "Owner/repo", reservation.version, reservation, "unused",
                               expected_origin=self.remote.as_uri())

    def prepare(self, reservation, runner=release.run_script):
        directory = self.checkout(reservation.source)
        release.apply_version(directory, reservation, runner=runner)
        result = self.publish(directory, reservation)
        # The following validation and build steps run on this checkout.
        self.assertEqual(git(directory, "rev-parse", "HEAD"), result)
        self.assertEqual(git(directory, "status", "--porcelain", "--untracked-files=all"), "")
        return result

    def assert_nothing_pushed(self, tip=None):
        self.assertEqual(git(self.remote, "rev-parse", "main"), tip or self.source)
        self.assertEqual(git(self.remote, "tag"), "")

    def test_version_only_edit_makes_one_commit_and_tag(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        self.assertNotEqual(result, self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), result)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1^{commit}"), result)
        self.assertEqual(git(self.remote, "rev-parse", f"{result}^"), self.source)
        self.assertEqual(git(self.remote, "diff", "--name-only", self.source, result), "VERSION")
        self.assertEqual(git(self.remote, "show", f"{result}:VERSION"), "1.0.1")
        self.assertEqual(git(self.remote, "show", "-s", "--format=%B", result),
                         f"Prepare release 1.0.1\n\nRelease-Preparation: {reservation.id}")

    def test_tag_carries_the_marker_ci_broker_compares(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        marker = json.dumps({"commit": result, "id": reservation.id, "repository": "owner/repo", "tag": "1.0.1"},
                            sort_keys=True, separators=(",", ":"))
        self.assertTrue(git(self.remote, "cat-file", "tag", "1.0.1")
                        .endswith(f"\n\nRelease 1.0.1\n\nagent-state-release: {marker}"))

    def test_no_change(self):
        result = self.prepare(self.reservation("1.0.0"))
        self.assertEqual(result, self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.0^{commit}"), self.source)

    def test_missing_script(self):
        self.script.unlink()
        self.commit("remove script")
        git(self.work, "push", "origin", "main")
        self.source = git(self.work, "rev-parse", "HEAD")
        with self.assertRaisesRegex(release.PreparationError, "executable"):
            self.prepare(self.reservation())
        self.assert_nothing_pushed()

    def test_failing_script(self):
        self.script.write_text("#!/bin/sh\nexit 3\n")
        self.source = self.commit("failing script")
        git(self.work, "push", "origin", "main")
        with self.assertRaisesRegex(release.PreparationError, "set-version.sh failed"):
            self.prepare(self.reservation())
        self.assert_nothing_pushed()

    def test_unrelated_edits(self):
        for extra in ("printf '# more\\n' >> .ci/set-version.sh", "echo notes > CHANGELOG.md", "printf '\\n' >> VERSION"):
            with self.subTest(extra=extra):
                self.script.write_text(SCRIPT + extra + "\n")
                self.source = self.commit("script with an unrelated edit")
                git(self.work, "push", "origin", "main")
                with self.assertRaises(release.PreparationError):
                    self.prepare(self.reservation())
                self.assert_nothing_pushed()

    def test_edits_outside_the_validated_set_before_publish(self):
        reservation = self.reservation()
        for name in ("extra.txt", ".ci/set-version.sh"):
            with self.subTest(name=name):
                directory = self.checkout()
                release.apply_version(directory, reservation)
                (directory / name).write_text("unrelated\n")
                with self.assertRaisesRegex(release.PreparationError, "unrelated"):
                    self.publish(directory, reservation)
                self.assert_nothing_pushed()

    def test_script_gets_neither_git_metadata_nor_the_step_environment(self):
        self.script.write_text("#!/bin/sh\n[ ! -e .git ] && [ -z \"$PREPARATION_TEST_SECRET\" ] || exit 9\n"
                               "printf '%s\\n' \"$2\" > VERSION\n")
        self.source = self.commit("inspecting script")
        git(self.work, "push", "origin", "main")
        with patch.dict(os.environ, {"PREPARATION_TEST_SECRET": "visible"}):
            self.prepare(self.reservation())

    def test_script_phase_refuses_the_write_token(self):
        with patch.dict(os.environ, {"RELEASE_PUSH_TOKEN": "present"}):
            with self.assertRaisesRegex(release.PreparationError, "without the write token"):
                release.apply_version(self.checkout(), self.reservation())

    def test_concurrent_push(self):
        reservation = self.reservation()
        directory = self.checkout()
        release.apply_version(directory, reservation)
        newer = self.concurrent_push()
        with self.assertRaisesRegex(release.PreparationError, "branch tip changed"):
            self.publish(directory, reservation)
        self.assert_nothing_pushed(newer)

    def test_concurrent_push_between_the_last_read_and_the_push(self):
        original, newer = release.Git.push, []
        def race(git_instance, *args):
            newer.append(self.concurrent_push())
            return original(git_instance, *args)
        with patch.object(release.Git, "push", race):
            with self.assertRaisesRegex(release.PreparationError, "atomic release push failed"):
                self.prepare(self.reservation())
        self.assert_nothing_pushed(newer[0])

    def test_historical_source_is_never_edited_and_the_branch_never_rewound(self):
        newer = self.concurrent_push()
        with self.assertRaisesRegex(release.PreparationError, "owner decision"):
            self.prepare(self.reservation(tip=newer))
        self.assert_nothing_pushed(newer)
        self.assertEqual(self.prepare(self.reservation("1.0.0", tip=newer)), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), newer)

    def test_existing_matching_manual_tag(self):
        for options in ((), ("-a", "-m", "by hand")):
            with self.subTest(annotated=bool(options)):
                git(self.work, "tag", *options, "1.0.0", self.source)
                git(self.work, "push", "origin", "1.0.0")
                before = git(self.remote, "rev-parse", "refs/tags/1.0.0")
                self.assertEqual(self.prepare(self.reservation("1.0.0", existing=True)), self.source)
                self.assertEqual(git(self.remote, "rev-parse", "refs/tags/1.0.0"), before)
                git(self.work, "tag", "-d", "1.0.0")
                git(self.work, "push", "origin", ":refs/tags/1.0.0")

    def test_existing_tag_with_other_version_metadata(self):
        git(self.work, "tag", "1.0.1", self.source)
        git(self.work, "push", "origin", "1.0.1")
        with self.assertRaisesRegex(release.PreparationError, "metadata does not match"):
            self.prepare(self.reservation(existing=True))
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1"), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.source)

    def test_existing_tag_at_another_commit(self):
        first = git(self.work, "rev-parse", "HEAD^")
        git(self.work, "tag", "1.0.0", first)
        git(self.work, "push", "origin", "1.0.0")
        with self.assertRaises(release.PreparationError):
            self.prepare(self.reservation("1.0.0", existing=True))
        self.assertEqual(git(self.remote, "rev-parse", "1.0.0"), first)

    def test_selected_tag_that_disappeared_is_not_recreated(self):
        with self.assertRaisesRegex(release.PreparationError, "disappeared"):
            self.prepare(self.reservation("1.0.0", existing=True))
        self.assert_nothing_pushed()

    def test_retry_adds_no_commit_or_tag(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        tag_object = git(self.remote, "rev-parse", "refs/tags/1.0.1")
        self.assertEqual(self.prepare(reservation), result)
        self.assertEqual(git(self.remote, "rev-parse", "refs/tags/1.0.1"), tag_object)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "3")

    def test_retry_after_the_branch_moved_on(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        git(self.work, "pull", "--ff-only", "origin", "main")
        newer = self.concurrent_push()
        self.assertEqual(self.prepare(reservation), result)
        self.assertEqual(git(self.remote, "rev-parse", "main"), newer)

    def test_lost_push_acknowledgement(self):
        original = release.Git.push
        def lose_ack(git_instance, *args):
            self.assertTrue(original(git_instance, *args))
            return False
        reservation = self.reservation()
        with patch.object(release.Git, "push", lose_ack):
            result = self.prepare(reservation)
        self.assertEqual(self.prepare(reservation), result)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "3")

    def test_parallel_job_of_the_same_reservation_wins_the_push(self):
        # A mobile release prepares in its Apple and its Android job.
        reservation = self.reservation()
        original, winner = release.Git.push, []
        def race(git_instance, *args):
            with patch.object(release.Git, "push", original):
                winner.append(self.prepare(reservation))
            return original(git_instance, *args)
        with patch.object(release.Git, "push", race):
            result = self.prepare(reservation)
        self.assertEqual([result], winner)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "3")

    def test_tag_of_another_reservation(self):
        result = self.prepare(self.reservation())
        with self.assertRaisesRegex(release.PreparationError, "this reservation"):
            self.prepare(self.reservation())
        self.assertEqual(git(self.remote, "rev-parse", "main"), result)

    def test_tag_must_match_version_and_build(self):
        record = json.dumps(dict(id=str(uuid.uuid4()), branch="main", source=self.source, tip=self.source,
                                 version="1.0.1", build=45, existing=False))
        self.assertEqual(release.Reservation.parse(record, "Owner/repo", "1.0.1_45").build, 45)
        with self.assertRaisesRegex(release.PreparationError, "tag does not match"):
            release.Reservation.parse(record, "Owner/repo", "1.0.1")

    def test_metadata_exact_fields(self):
        reservation = self.reservation()
        numbered = release.Reservation(reservation.id, "main", self.source, self.source, "1.0.1", 8, False)
        for path, before, after, reserved in (
            ("VERSION", b"1.0.0\n", b"1.0.1\n", reservation),
            ("VERSION", b"MARKETING_VERSION = 1.0.0\nCURRENT_PROJECT_VERSION = 7\n",
             b"MARKETING_VERSION = 1.0.1\nCURRENT_PROJECT_VERSION = 8\n", numbered),
            ("pubspec.yaml", b"name: app\nversion: 1.0.0+7\n", b"name: app\nversion: 1.0.1+8\n", numbered),
            ("app/build.gradle.kts", b'  versionCode = 7\n  versionName = "1.0.0"\n',
             b'  versionCode = 8\n  versionName = "1.0.1"\n', numbered),
            ("agent-client/package.json", b'{"version":"1.0.0","name":"agent"}',
             b'{"version":"1.0.1","name":"agent"}', reservation),
            ("website/package-lock.json", b'{"version":"1.0.0","packages":{"":{"version":"1.0.0"},"dep":{"version":"1.0.0"}}}',
             b'{"version":"1.0.1","packages":{"":{"version":"1.0.1"},"dep":{"version":"1.0.0"}}}', reservation),
            ("chart/Chart.yaml", b'version: 1.0.0\nappVersion: "1.0.0"\n', b'version: 1.0.1\nappVersion: "1.0.1"\n', reservation),
            ("RELEASE.md", b'The current standalone version is `1.0.0`.\n', b'The current standalone version is `1.0.1`.\n', reservation),
        ):
            with self.subTest(path=path, before=before):
                release.validate_metadata(path, before, after, reserved)
                with self.assertRaises(release.PreparationError):
                    release.validate_metadata(path, before, before, reserved)
                with self.assertRaises(release.PreparationError):
                    release.validate_metadata(path, before, after + b" ", reserved)
        with self.assertRaises(release.PreparationError):
            release.validate_metadata("website/package.json", b'{"version":"1.0.0","name":"agent"}',
                                      b'{"version":"1.0.1", "name":"agent"}', reservation)


if __name__ == "__main__":
    unittest.main()
