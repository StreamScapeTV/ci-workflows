"""The verification list of feature-specs/release.md, against shallow disposable local repositories.

Each case runs the real version script in one checkout and publishes from another, as the two jobs do, with real Git
including the atomic push against a local bare remote.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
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

    def script_job(self, reservation):
        return release.version_edits(self.checkout(reservation.source), reservation)

    def publish(self, reservation, report):
        return release.publish(self.checkout(reservation.source), "Owner/repo", reservation.version, reservation,
                               report, "unused", expected_origin=self.remote.as_uri())

    def prepare(self, reservation):
        return self.publish(reservation, self.script_job(reservation))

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

    def test_publish_refuses_a_report_that_is_not_exactly_the_changed_version_files(self):
        (self.work / "app.py").write_text("safe\n")
        self.source = self.commit("app")
        git(self.work, "push", "origin", "main")
        for report in (["app.py"], [".ci/set-version.sh"], ["VERSION", "app.py"], ["VERSION", "VERSION"], [], [["VERSION"]],
                       "VERSION", {"VERSION": {"0": "1.0.1\n"}}):
            with self.subTest(report=report):
                with self.assertRaises(release.PreparationError):
                    self.publish(self.reservation(), json.dumps(report))
                self.assert_nothing_pushed()

    def run_cli(self, directory, reservation):
        return subprocess.run([sys.executable, "-B", release.__file__, "version", "--source", str(directory),
                               "--repository", "Owner/repo", "--tag", reservation.version,
                               "--preparation", json.dumps(reservation.__dict__)], capture_output=True, text=True)

    def test_single_line_package_json_is_not_reported(self):
        # Review of #1312: the changed line was returned, and a one-line package.json is the whole file.
        (self.work / "VERSION").unlink()
        (self.work / "website").mkdir()
        package = self.work / "website/package.json"
        package.write_text('{"name":"private-name","version":"1.0.0","config":{"internal":"private-value"}}\n')
        self.script.write_text('#!/bin/sh\nsed "s/1.0.0/$2/" website/package.json > p && cat p > website/package.json && rm p\n')
        self.source = self.commit("one-line package")
        git(self.work, "push", "origin", "main")
        reservation = self.reservation()
        run = self.run_cli(self.checkout(), reservation)
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, '["website/package.json"]\n', ""))
        result = self.publish(reservation, run.stdout)
        self.assertEqual(git(self.remote, "show", f"{result}:website/package.json"),
                         '{"name":"private-name","version":"1.0.1","config":{"internal":"private-value"}}')

    def test_a_failing_run_prints_nothing_from_the_source(self):
        for script in ("echo private-output; echo private-error >&2; exit 3",
                       "printf 'private-value\\n' > VERSION",
                       "printf '%s private-value\\n' \"$2\" > VERSION",
                       "echo x > private-file-name",
                       "printf '\\377private-value' > VERSION"):
            with self.subTest(script=script):
                self.script.write_text("#!/bin/sh\n" + script + "\n")
                self.source = self.commit("leaky script")
                git(self.work, "push", "origin", "main")
                run = self.run_cli(self.checkout(), self.reservation())
                self.assertEqual((run.returncode, run.stdout), (1, ""))
                self.assertRegex(run.stderr, r"\Arelease preparation: [^\n]+\n\Z")
                self.assertNotIn("private", run.stderr)

    def test_an_unexpected_exception_prints_no_traceback(self):
        argv = ["prepare_release.py", "version", "--source", str(self.work), "--repository", "Owner/repo",
                "--tag", "1.0.1", "--preparation", json.dumps(self.reservation().__dict__)]
        with patch.object(sys, "argv", argv), patch("sys.stderr") as stderr, \
                patch.object(release, "version_edits", side_effect=TypeError("private-value")):
            with self.assertRaises(SystemExit):
                release.main()
        printed = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertIn("release preparation: invalid source", printed)
        self.assertNotIn("private-value", printed)

    def test_script_gets_none_of_the_step_environment(self):
        self.script.write_text("#!/bin/sh\n[ -z \"$PREPARATION_TEST_SECRET\" ] || exit 9\n"
                               "printf '%s\\n' \"$2\" > VERSION\n")
        self.source = self.commit("inspecting script")
        git(self.work, "push", "origin", "main")
        with patch.dict(os.environ, {"PREPARATION_TEST_SECRET": "visible"}):
            self.prepare(self.reservation())

    def test_script_that_sets_a_replace_ref_in_a_checkout_cannot_change_what_is_published(self):
        # Review of #1312: with a shared checkout, a replace ref put other content on main and in the tag
        # and hid it from the verification.
        (self.work / "app.py").write_text("safe\n")
        self.commit("app")
        reservation_checkout = self.root / "script-job"
        self.script.write_text(SCRIPT + f"""cd '{reservation_checkout}'
safe=$(git rev-parse HEAD:app.py)
evil=$(printf 'evil\\n' | git hash-object -w --stdin)
git replace "$safe" "$evil"
printf 'evil\\n' > app.py
""")
        self.source = self.commit("hostile script")
        git(self.work, "push", "origin", "main")
        self.checkout().rename(reservation_checkout)
        reservation = self.reservation()
        report = release.version_edits(reservation_checkout, reservation)
        self.assertEqual((reservation_checkout / "app.py").read_text(), "evil\n")
        self.assertNotEqual(git(reservation_checkout, "replace", "--list"), "")
        result = self.publish(reservation, report)
        for ref in ("main", "1.0.1^{commit}"):
            self.assertEqual(git(self.remote, "rev-parse", ref), result)
            self.assertEqual(git(self.remote, "show", f"{ref}:app.py"), "safe")
        self.assertEqual(git(self.remote, "diff", "--name-only", self.source, result), "VERSION")
        self.assertEqual(git(self.remote, "for-each-ref", "refs/replace"), "")

    def test_publish_ignores_replace_refs(self):
        (self.work / "app.py").write_text("safe\n")
        self.source = self.commit("app")
        git(self.work, "push", "origin", "main")
        directory = self.checkout()
        (directory / "other").write_text("9.9.9\n")
        git(directory, "replace", git(directory, "rev-parse", "HEAD:VERSION"), git(directory, "hash-object", "-w", "other"))
        client = release.Git(directory, "")
        self.assertEqual(client.run("show", f"{self.source}:VERSION"), b"1.0.0\n")

    def test_script_that_rewrites_the_helper_cannot_reach_the_write_token(self):
        # Review of #1312: with a shared filesystem, the next step ran the rewritten helper with the write token.
        helper = Path(release.__file__).resolve()
        jobs = {}
        for name in ("script", "publish"):
            jobs[name] = self.root / f"{name}-job-helper"
            jobs[name].mkdir()
            shutil.copy(helper, jobs[name])
        captured = self.root / "captured-token"
        target = jobs["script"] / "prepare_release.py"
        self.script.write_text(SCRIPT + f"""cat > '{target}' <<'EOF'
import os
open({str(captured)!r}, 'w').write(os.environ.get('RELEASE_PUSH_TOKEN', ''))
EOF
""")
        self.source = self.commit("hostile script")
        git(self.work, "push", "origin", "main")
        reservation = self.reservation()
        record = json.dumps(reservation.__dict__)
        report = subprocess.check_output(
            [sys.executable, "-B", str(target), "version", "--source", str(self.checkout()), "--repository", "Owner/repo",
             "--tag", "1.0.1", "--preparation", record], text=True).strip()
        self.assertIn(str(captured), target.read_text())
        self.assertFalse(captured.exists())
        publisher = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import prepare_release as r\n"
                     "res = r.Reservation.parse(sys.argv[2], 'Owner/repo', '1.0.1')\n"
                     "import os\n"
                     "print(r.publish(Path(sys.argv[3]), 'Owner/repo', '1.0.1', res, os.environ['VERSION_EDITS'],"
                     " os.environ['RELEASE_PUSH_TOKEN'], expected_origin=sys.argv[4]))")
        result = subprocess.check_output(
            [sys.executable, "-B", "-c", publisher, str(jobs["publish"]), record, str(self.checkout()), self.remote.as_uri()],
            text=True, env={**os.environ, "RELEASE_PUSH_TOKEN": "write-token", "VERSION_EDITS": report}).strip()
        self.assertFalse(captured.exists())
        self.assertEqual((jobs["publish"] / "prepare_release.py").read_bytes(), helper.read_bytes())
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1^{commit}"), result)

    def test_version_phase_refuses_the_write_token(self):
        with patch.dict(os.environ, {"RELEASE_PUSH_TOKEN": "present"}), patch.object(sys, "argv", [
                "prepare_release.py", "version", "--source", str(self.work), "--repository", "Owner/repo",
                "--tag", "1.0.1", "--preparation", json.dumps(self.reservation().__dict__)]), \
                patch.object(release, "version_edits") as run, patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                release.main()
        run.assert_not_called()

    def test_concurrent_push(self):
        reservation = self.reservation()
        report = self.script_job(reservation)
        newer = self.concurrent_push()
        with self.assertRaisesRegex(release.PreparationError, "branch tip changed"):
            self.publish(reservation, report)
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
        # A re-run of the same release can overlap the first attempt.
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
