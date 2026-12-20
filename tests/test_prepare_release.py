"""The verification list of feature-specs/release.md, against shallow disposable local repositories.

Each case runs the real version script in one checkout and publishes from a new clone, as the job does, with real Git
including the atomic push against a local bare remote.
"""
import json
import os
from pathlib import Path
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

    def push_script(self, body, message="script"):
        self.script.write_text("#!/bin/sh\n" + body + "\n")
        self.source = self.commit(message)
        git(self.work, "push", "origin", "main")

    def concurrent_push(self):
        sha = self.commit("concurrent", empty=True)
        git(self.work, "push", "origin", "main")
        return sha

    def checkout(self, sha=None):
        """A new depth-one checkout of the authorized commit, as each clone of the job is."""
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

    def publish(self, reservation, patch):
        return release.publish(self.checkout(reservation.source), "Owner/repo", reservation.version, reservation,
                               patch, "unused", expected_origin=self.remote.as_uri())

    def prepare(self, reservation):
        return self.publish(reservation, release.version_patch(self.checkout(reservation.source), reservation))

    def assert_nothing_pushed(self, tip=None):
        self.assertEqual(git(self.remote, "rev-parse", "main"), tip or self.source)
        self.assertEqual(git(self.remote, "tag"), "")

    def test_the_script_decides_which_files_change_and_one_commit_and_tag_result(self):
        self.push_script("printf '%s\\n' \"$2\" > VERSION\nmkdir -p app\nprintf 'version=%s\\n' \"$2\" > app/info.txt\n"
                         "printf 'x\\n' > new-file")
        reservation = self.reservation()
        result = self.prepare(reservation)
        self.assertEqual(git(self.remote, "rev-parse", "main"), result)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1^{commit}"), result)
        self.assertEqual(git(self.remote, "rev-parse", f"{result}^"), self.source)
        self.assertEqual(git(self.remote, "diff", "--name-only", self.source, result), "VERSION\napp/info.txt\nnew-file")
        self.assertEqual(git(self.remote, "show", "-s", "--format=%B", result),
                         f"Prepare release 1.0.1\n\nRelease-Preparation: {reservation.id}")
        self.assertEqual(git(self.remote, "rev-list", "--count", f"{self.source}..main"), "1")

    def test_tag_carries_the_marker_ci_broker_compares(self):
        reservation = self.reservation()
        result = self.prepare(reservation)
        marker = json.dumps({"commit": result, "id": reservation.id, "repository": "owner/repo", "tag": "1.0.1"},
                            sort_keys=True, separators=(",", ":"))
        self.assertTrue(git(self.remote, "cat-file", "tag", "1.0.1")
                        .endswith(f"\n\nRelease 1.0.1\n\nagent-state-release: {marker}"))

    def test_no_change_makes_no_commit_but_tags_the_authorized_commit(self):
        self.assertEqual(self.prepare(self.reservation("1.0.0")), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "main"), self.source)
        self.assertEqual(git(self.remote, "rev-parse", "1.0.0^{commit}"), self.source)

    def test_missing_not_executable_or_failing_script(self):
        for how in ("missing", "not executable", "failing"):
            with self.subTest(how=how):
                if how == "missing":
                    self.script.unlink()
                    self.source = self.commit("remove script")
                elif how == "not executable":
                    self.script.write_text(SCRIPT)
                    self.script.chmod(0o644)
                    self.source = self.commit("plain file")
                else:
                    self.script.write_text("#!/bin/sh\nexit 3\n")
                    self.script.chmod(0o755)
                    self.source = self.commit("failing script")
                git(self.work, "push", "origin", "main")
                with self.assertRaisesRegex(release.PreparationError, "set-version.sh"):
                    self.prepare(self.reservation())
                self.assert_nothing_pushed()

    def test_results_that_touch_protected_paths_links_modes_or_deletions_are_refused(self):
        (self.work / "tool.sh").write_text("#!/bin/sh\n")
        (self.work / "gone.txt").write_text("x\n")
        (self.work / ".github/workflows").mkdir(parents=True)
        (self.work / ".github/workflows/ci.yml").write_text("on: push\n")
        self.commit("more files")
        for name, body in (("edits .ci", "echo '# x' >> .ci/set-version.sh"),
                           ("adds to .ci", "echo x > .ci/other.sh"),
                           ("adds to .github", "echo x > .github/workflows/new.yml"),
                           ("edits .github", "echo x >> .github/workflows/ci.yml"),
                           ("link", "ln -s VERSION link"),
                           ("mode", "chmod +x gone.txt"),
                           ("deletion", "rm gone.txt"),
                           ("moves HEAD", "git -c user.name=a -c user.email=a@example.invalid commit -q --allow-empty -m x")):
            with self.subTest(name=name):
                self.push_script(body, name)
                with self.assertRaises(release.PreparationError):
                    self.prepare(self.reservation())
                self.assert_nothing_pushed()

    def test_publish_refuses_a_patch_that_touches_protected_paths(self):
        reservation = self.reservation()
        directory = self.checkout()
        (directory / ".github").mkdir()
        (directory / ".github/x.yml").write_text("x\n")
        git(directory, "add", "--all")
        patch_text = subprocess.check_output(["git", "-C", str(directory), "diff", "--cached", "--binary", "--full-index"])
        with self.assertRaises(release.PreparationError):
            self.publish(reservation, patch_text)
        self.assert_nothing_pushed()

    def run_cli(self, phase, directory, reservation, patch_file, **env):
        return subprocess.run([sys.executable, "-B", release.__file__, phase, "--source", str(directory), "--patch", str(patch_file),
                               "--repository", "Owner/repo", "--tag", reservation.version,
                               "--preparation", json.dumps(reservation.__dict__)], capture_output=True, text=True,
                              env={**os.environ, **env})

    def run_cli_relative(self, phase, workspace, reservation, patch_name):
        return subprocess.run([sys.executable, "-B", release.__file__, phase, "--source", "source", "--patch", patch_name,
                               "--repository", "Owner/repo", "--tag", reservation.version,
                               "--preparation", json.dumps(reservation.__dict__)], capture_output=True, text=True, cwd=workspace)

    def test_nothing_from_the_source_is_printed(self):
        self.push_script("printf 'secret-content %s\\n' \"$2\" > VERSION; echo secret-output; echo secret-error >&2")
        reservation = self.reservation()
        patch_file = self.root / "version.patch"
        done = self.run_cli("version", self.checkout(), reservation, patch_file)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertIn("secret-content", patch_file.read_text())
        self.assertEqual(release.publish(self.checkout(), "Owner/repo", "1.0.1", reservation, patch_file.read_bytes(),
                                         "unused", expected_origin=self.remote.as_uri()),
                         git(self.remote, "rev-parse", "main"))

    def test_failures_print_one_fixed_line_and_no_source(self):
        for body in ("echo secret-output; echo secret-error >&2; exit 3", "ln -s secret-target link", "rm VERSION"):
            with self.subTest(body=body):
                self.push_script(body)
                done = self.run_cli("version", self.checkout(), self.reservation(), self.root / "p")
                self.assertEqual((done.returncode, done.stdout), (1, ""))
                self.assertRegex(done.stderr, r"\Arelease preparation: [^\n]+\n\Z")
                self.assertNotIn("secret", done.stderr)

    def test_an_unexpected_exception_names_the_phase_and_function_but_no_source(self):
        def explode(source, reservation):
            raise RuntimeError("secret-message secret/path")
        argv = ["prepare_release.py", "version", "--source", str(self.work), "--patch", str(self.root / "p"),
                "--repository", "Owner/repo", "--tag", "1.0.1", "--preparation", json.dumps(self.reservation().__dict__)]
        with patch.object(sys, "argv", argv), patch("sys.stderr") as stderr, patch.object(release, "version_patch", explode):
            with self.assertRaises(SystemExit):
                release.main()
        printed = "".join(call.args[0] for call in stderr.write.call_args_list)
        self.assertEqual(printed, "release preparation: version failed in main (RuntimeError)\n")

    def test_a_relative_source_path_works_as_the_workflow_step_passes_it(self):
        # The step runs `prepare_release.py version --source source` from the workspace; the first real release of the
        # single-job design failed because the script path was resolved against the script's own working directory.
        reservation = self.reservation()
        workspace = self.root / "workspace"
        workspace.mkdir()
        self.checkout().rename(workspace / "source")
        done = self.run_cli_relative("version", workspace, reservation, "version.patch")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertIn("+1.0.1", (workspace / "version.patch").read_text())
        self.checkout().rename(workspace / "publish-source")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(workspace)
        result = release.publish(Path("publish-source"), "Owner/repo", "1.0.1", reservation,
                                 Path("version.patch").read_bytes(), "unused", expected_origin=self.remote.as_uri())
        self.assertEqual(git(self.remote, "rev-parse", "1.0.1^{commit}"), result)
        self.assertEqual(git(self.remote, "show", f"{result}:VERSION"), "1.0.1")

    def test_the_failing_line_tells_which_phase_failed(self):
        for phase, extra, expected in (("version", ["--source", "missing-dir"], "release preparation: Git rev-parse failed"),
                                       ("publish", ["--source", "missing-dir"], "release preparation: RELEASE_PUSH_TOKEN is required")):
            with self.subTest(phase=phase):
                done = subprocess.run([sys.executable, "-B", release.__file__, phase, *extra, "--patch", "p",
                                       "--repository", "Owner/repo", "--tag", "1.0.1",
                                       "--preparation", json.dumps(self.reservation().__dict__)],
                                      capture_output=True, text=True, cwd=self.root, env={**os.environ, "RELEASE_PUSH_TOKEN": ""})
                self.assertEqual(done.returncode, 1)
                self.assertIn(expected, done.stderr)

    def test_the_script_cannot_reach_the_next_step_through_the_runner_files(self):
        files = {name: self.root / name for name in ("GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")}
        for file in files.values():
            file.touch()
        # The script tries every runner file it could be given, then insists it has no token.
        self.push_script(
            "for target in \"$GITHUB_ENV\" \"$GITHUB_PATH\" \"$GITHUB_OUTPUT\"; do\n"
            "  [ -z \"$target\" ] || { echo PYTHONPATH=/tmp >> \"$target\"; echo /tmp >> \"$target\"; }\n"
            "done\n"
            "[ -z \"${ACTIONS_RUNTIME_TOKEN:-}\" ] || exit 9\n"
            "printf '%s\\n' \"$2\" > VERSION")
        env = {**{name: str(file) for name, file in files.items()}, "ACTIONS_RUNTIME_TOKEN": "present"}
        with patch.dict(os.environ, env):
            patch_bytes = release.version_patch(self.checkout(), self.reservation())
        self.assertIn(b"+1.0.1", patch_bytes)
        self.assertEqual([file.read_text() for file in files.values()], ["", "", ""])

    def test_version_phase_refuses_the_write_token(self):
        done = self.run_cli("version", self.checkout(), self.reservation(), self.root / "p", RELEASE_PUSH_TOKEN="present")
        self.assertEqual(done.returncode, 1)
        self.assertFalse((self.root / "p").exists())

    def test_concurrent_push(self):
        reservation = self.reservation()
        patch_bytes = release.version_patch(self.checkout(), reservation)
        newer = self.concurrent_push()
        with self.assertRaisesRegex(release.PreparationError, "branch tip changed"):
            self.publish(reservation, patch_bytes)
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

    def test_historical_source_is_never_changed_and_the_branch_never_rewound(self):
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

    def test_existing_tag_whose_source_needs_changes(self):
        git(self.work, "tag", "1.0.1", self.source)
        git(self.work, "push", "origin", "1.0.1")
        with self.assertRaisesRegex(release.PreparationError, "does not match"):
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

    def test_overlapping_run_of_the_same_reservation_wins_the_push(self):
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

    def push_changelog(self, text):
        (self.work / "CHANGELOG.md").write_text(text)
        self.source = self.commit("changelog")
        git(self.work, "push", "origin", "main")

    def test_a_changelog_has_its_unreleased_entries_promoted_in_the_release_commit(self):
        self.push_changelog("# Changelog\n\n## Unreleased\n\n### Added\n\n- Opens clusters\n")
        reservation = self.reservation(version="1.0.1")
        result = self.prepare(reservation)
        changed = git(self.remote, "diff", "--name-only", self.source, result)
        self.assertEqual(changed, "CHANGELOG.md\nVERSION")
        text = git(self.remote, "show", f"{result}:CHANGELOG.md")
        self.assertIn("## Unreleased\n\n## 1.0.1\n\n### Added\n\n- Opens clusters", text)

    def test_a_changelog_without_entries_stops_the_release_before_any_push(self):
        self.push_changelog("# Changelog\n\n## Unreleased\n")
        with self.assertRaisesRegex(release.PreparationError, "CHANGELOG.md has no valid Unreleased entries"):
            self.prepare(self.reservation(version="1.0.1"))
        self.assert_nothing_pushed()

    def test_a_project_without_a_changelog_is_not_affected(self):
        result = self.prepare(self.reservation())
        self.assertNotIn("CHANGELOG.md", git(self.remote, "ls-tree", "--name-only", result))


if __name__ == "__main__":
    unittest.main()
