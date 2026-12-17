import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from scripts.ci import prepare_release as release


def git(directory, *args):
    return subprocess.check_output(["git", "-C", str(directory), *args], stderr=subprocess.DEVNULL).decode().strip()


class ReleasePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.remote = root / "remote.git"
        self.work = root / "author"
        self.checkout = root / "checkout"
        git(root, "init", "--bare", str(self.remote))
        git(root, "init", "-b", "main", str(self.work))
        git(self.work, "config", "user.name", "Test")
        git(self.work, "config", "user.email", "test@example.invalid")
        (self.work / "VERSION").write_text("1.0.0\n")
        (self.work / ".ci").mkdir()
        self.script = self.work / ".ci/set-version.sh"
        self.script.write_text("#!/bin/sh\n[ \"$1\" = --version ] && [ \"$3\" = --build-number ]\nprintf '%s\\n' \"$2\" > VERSION\n")
        self.script.chmod(0o755)
        self.commit("initial")
        self.commit("second", empty=True)
        git(self.work, "remote", "add", "origin", str(self.remote))
        git(self.work, "push", "origin", "main")
        git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.clone()
        self.source = git(self.checkout, "rev-parse", "HEAD")

    def commit(self, message, empty=False):
        git(self.work, "add", ".")
        git(self.work, "commit", *(["--allow-empty"] if empty else []), "-m", message)

    def clone(self):
        git(self.remote.parent, "clone", "--depth=1", self.remote.as_uri(), str(self.checkout))
        self.assertEqual(git(self.checkout, "rev-list", "--count", "HEAD"), "1")

    def reservation(self, version="1.0.1", **changes):
        record = dict(id=str(uuid.uuid4()), branch="main", source=self.source, tip=self.source,
                      version=version, build=0, existing=False)
        record.update(changes)
        return release.Reservation.parse(json.dumps(record), "Owner/repo", version)

    @staticmethod
    def run_script(directory, reservation):
        # Test the preparation logic against an isolated copy with a fixed shell.
        # The production Docker boundary is separately checked below.
        if (directory / ".git").exists():
            raise AssertionError("Git metadata escaped the sandbox boundary")
        subprocess.run([".ci/set-version.sh", "--version", reservation.version,
                        "--build-number", str(reservation.build)], cwd=directory,
                       env={"PATH": "/bin:/usr/bin"}, check=True, stdout=subprocess.DEVNULL)

    def prepare(self, reservation, runner=None):
        return release.prepare(self.checkout, "Owner/repo", reservation.version, reservation, "unused",
                               expected_origin=self.remote.as_uri(), runner=runner or self.run_script)

    def test_version_commit_and_retry(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        self.assertNotEqual(result, self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), result)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1^{commit}"), result)
        self.assertEqual(git(self.remote, "rev-parse", f"{result}^"), self.source)
        self.assertEqual(git(self.remote, "show", f"{result}:VERSION"), "1.0.1")
        self.assertEqual(git(self.remote, "show", "-s", "--format=%B", result),
                         f"Prepare release 1.0.1\n\nRelease-Preparation: {reservation.id}")
        self.assertIn(f'"id":"{reservation.id}"', git(self.remote, "cat-file", "tag", "1.0.1"))
        self.assertEqual(self.prepare(reservation), result)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), "3")

    def test_no_change(self):
        result = self.prepare(self.reservation("1.0.0"))
        self.assertEqual(result, self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.0^{commit}"), self.source)

    def test_existing_matching_tag(self):
        git(self.work, "tag", "1.0.0", self.source)
        git(self.work, "push", "origin", "1.0.0")
        self.assertEqual(self.prepare(self.reservation("1.0.0", existing=True)), self.source)

    def test_existing_conflicting_tag(self):
        git(self.work, "tag", "1.0.1", self.source)
        git(self.work, "push", "origin", "1.0.1")
        with self.assertRaisesRegex(release.PreparationError, "metadata does not match"):
            self.prepare(self.reservation(existing=True))
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1"), self.source)

    def test_missing_script(self):
        self.script.unlink()
        self.commit("remove script")
        git(self.work, "push", "origin", "main")
        import shutil
        shutil.rmtree(self.checkout)
        self.clone()
        self.source = git(self.checkout, "rev-parse", "HEAD")
        with self.assertRaisesRegex(release.PreparationError, "executable"):
            self.prepare(self.reservation())

    def test_unrelated_edit(self):
        def runner(directory, reservation):
            self.run_script(directory, reservation)
            (directory / ".ci/set-version.sh").write_text("altered")
        with self.assertRaisesRegex(release.PreparationError, "unrelated"):
            self.prepare(self.reservation(), runner)
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.source)
        self.assertEqual(git(self.remote, "tag"), "")

    def test_historical_source_needs_owner_decision_for_edits(self):
        self.commit("concurrent", empty=True)
        git(self.work, "push", "origin", "main")
        newer = git(self.remote, "rev-parse", "main")
        with self.assertRaisesRegex(release.PreparationError, "owner decision"):
            self.prepare(self.reservation(tip=newer))
        self.assertEqual(self.prepare(self.reservation("1.0.0", tip=newer)), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), newer)

    def test_concurrent_push(self):
        def runner(directory, reservation):
            self.run_script(directory, reservation)
            self.commit("concurrent", empty=True)
            git(self.work, "push", "origin", "main")
        with self.assertRaisesRegex(release.PreparationError, "atomic release push failed"):
            self.prepare(self.reservation(), runner)
        self.assertEqual(git(self.remote, "rev-parse", "main"), git(self.work, "rev-parse", "HEAD"))
        self.assertEqual(git(self.remote, "tag"), "")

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

    def test_existing_other_reservation_version_commit(self):
        first = self.reservation()
        self.prepare(first)
        with self.assertRaisesRegex(release.PreparationError, "this reservation"):
            self.prepare(self.reservation())

    def test_sandbox_mount_and_environment(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            release.sandbox_run(Path("/temp/copy"), self.reservation())
        command = run.call_args.args[0]
        env = run.call_args.kwargs["env"]
        self.assertIn("--network=none", command)
        self.assertIn("--read-only", command)
        self.assertIn("--cap-drop=ALL", command)
        self.assertIn("type=bind,source=/temp/copy,target=/source", command)
        self.assertEqual(set(env), {"PATH", "DOCKER_CONFIG"})

    def test_metadata_exact_fields(self):
        reservation = self.reservation()
        for path, before, after in (
            ("VERSION", b"1.0.0\n", b"1.0.1\n"),
            ("agent-client/package.json", b'{"version":"1.0.0","name":"agent"}',
             b'{"version":"1.0.1","name":"agent"}'),
            ("website/package-lock.json", b'{"version":"1.0.0","packages":{"":{"version":"1.0.0"},"dep":{"version":"1.0.0"}}}',
             b'{"version":"1.0.1","packages":{"":{"version":"1.0.1"},"dep":{"version":"1.0.0"}}}'),
            ("chart/Chart.yaml", b'version: 1.0.0\nappVersion: "1.0.0"\n', b'version: 1.0.1\nappVersion: "1.0.1"\n'),
            ("RELEASE.md", b'The current standalone version is `1.0.0`.\n', b'The current standalone version is `1.0.1`.\n'),
        ):
            with self.subTest(path=path):
                release.validate_metadata(path, before, after, reservation)
                with self.assertRaises(release.PreparationError):
                    release.validate_metadata(path, before, before, reservation)
        with self.assertRaises(release.PreparationError):
            release.validate_metadata("website/package.json", b'{"version":"1.0.0","name":"agent"}',
                                      b'{"version":"1.0.1", "name":"agent"}', reservation)


if __name__ == "__main__":
    unittest.main()
