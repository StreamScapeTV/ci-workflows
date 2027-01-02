"""prepare-release.yml (a plain job ci-broker dispatches) and scripts/ci/set-version.sh."""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/prepare-release.yml"
SET_VERSION = ROOT / "scripts/ci/set-version.sh"
PUSH = ROOT / "scripts/ci/prepare-push.sh"
RECORD = ROOT / "scripts/ci/release_commit.py"


class PrepareReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.document = yaml.safe_load(WORKFLOW.read_text())
        (self.job_id, self.job), = self.document["jobs"].items()
        self.names = [step.get("name", "") for step in self.job["steps"]]

    def test_dispatch_contract(self):
        on = self.document.get("on") or self.document[True]
        self.assertEqual(set(on), {"workflow_dispatch"})
        inputs = on["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"request_id", "repository", "ref", "is_tag", "operation", "options"})
        self.assertTrue(all(spec["type"] == "string" for spec in inputs.values()))
        self.assertEqual(inputs["operation"]["default"], "prepare")
        self.assertEqual(inputs["options"]["default"], "{}")
        self.assertEqual(self.document["run-name"], "CI prepare-release ${{ inputs.request_id }}")
        self.assertEqual(self.document["permissions"], {"contents": "read"})
        self.assertIn("runner_label || 'ubuntu-latest'", self.job["runs-on"])

    def test_job_is_not_named_after_an_operation(self):
        operations = {"lint", "test", "build", "release", "prepare", "quality"}
        self.assertNotIn(self.job.get("name", self.job_id), operations)

    def test_stage_steps(self):
        for name in ("stage prepare requested", "stage prepare passed", "stage prepare failed"):
            self.assertIn(name, self.names)
        self.assertEqual(self.names[0], "stage prepare requested")
        failed = self.job["steps"][self.names.index("stage prepare failed")]
        self.assertIn("failure()", failed["if"])
        self.assertIn("exit 1", failed["run"])

    def test_write_token_exists_only_after_the_stamp(self):
        ids = [step.get("id") for step in self.job["steps"]]
        write = ids.index("write_token")
        self.assertLess(ids.index("stamp"), write)
        self.assertLess(write, ids.index("publish"))
        writes = [i for i, step in enumerate(self.job["steps"]) if step.get("with", {}).get("permission-contents") == "write"]
        self.assertEqual(writes, [write])
        self.assertIn("scripts/ci/prepare-push.sh", self.job["steps"][ids.index("publish")]["run"])
        push = PUSH.read_text()
        self.assertIn("--atomic", push)
        self.assertNotRegex(push, r"--force|push -f|[ \"']\+(HEAD|refs/)")

    def test_the_central_actions_stay_for_their_post_steps(self):
        local = [step["uses"] for step in self.job["steps"] if step.get("uses", "").startswith("./central-ci/")]
        self.assertTrue(local)
        for step in self.job["steps"]:
            words = step.get("run", "").split()
            if "rm" in words:
                self.assertNotIn("central-ci", words, f"{step.get('name')} removes the actions whose post steps run after it")

    def test_inputs_never_interpolated_into_scripts(self):
        for step in self.job["steps"]:
            self.assertNotIn("${{", step.get("run", ""), step.get("name"))


class ReleaseCommitTests(unittest.TestCase):
    """The tagged commit reaches Agent State with the release (release_commit.py)."""

    JOB = "11111111-2222-3333-4444-555555555555"
    ENV = {"AGENT_STATE_URL": "https://state.example.invalid", "AGENT_STATE_KEY": "k", "REQUEST_ID": JOB, "COMMIT": "a" * 40}

    def run_script(self, opener, **env):
        sys.path.insert(0, str(RECORD.parent))
        self.addCleanup(sys.path.remove, str(RECORD.parent))
        module = importlib.import_module(RECORD.stem)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = module.main({**self.ENV, **env}, opener)
        return code, out.getvalue() + err.getvalue()

    def test_the_workflow_records_what_the_publish_step_tagged(self):
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["preparation"]["steps"]
        ids = [step.get("id") for step in steps]
        record = next(i for i, step in enumerate(steps) if "release_commit.py" in step.get("run", ""))
        self.assertGreater(record, ids.index("publish"))
        self.assertEqual(steps[record]["env"]["COMMIT"], "${{ steps.publish.outputs.commit }}")
        self.assertNotIn("if", steps[record], "a failed push records nothing")

    def test_the_commit_is_recorded_for_the_job_of_the_hosted_machine(self):
        sent = []

        def opener(request, timeout):
            sent.append((request.full_url, json.loads(request.data)))
            return io.BytesIO(b'{"commit_sha": null}')

        self.assertEqual(self.run_script(opener)[0], 0)
        self.assertEqual(sent, [("https://state.example.invalid/rpc/record_release_commit",
                                 {"p_job_id": self.JOB, "p_machine": "github", "p_commit": "a" * 40})])

    def test_an_unreachable_agent_state_warns_and_does_not_fail_a_pushed_release(self):
        def opener(request, timeout):
            raise urllib.error.URLError("down")

        code, said = self.run_script(opener)
        self.assertEqual(code, 0)
        self.assertIn("::warning::", said)


class PushTests(unittest.TestCase):
    """prepare-push.sh against a bare repository as origin, from a checkout of depth 1 like the workflow's."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.origin, self.other, self.source = self.dir / "origin.git", self.dir / "other", self.dir / "source"
        self.git(self.dir, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.dir, "clone", "-q", str(self.origin), str(self.other))
        self.move("VERSION", "0.1.0\n")
        self.move("history", "two commits, so that depth 1 is shallow\n")
        self.git(self.dir, "clone", "-q", "--depth=1", "-b", "main", self.origin.as_uri(), str(self.source))
        (self.source / "VERSION").write_text("1.0.0\n")  # stamped
        (self.dir / "temp/ci-work").mkdir(parents=True)

    def git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              env=self.env, capture_output=True, text=True, check=True).stdout.strip()

    def move(self, name, text):
        """Another commit lands on the branch."""
        (self.other / name).write_text(text)
        self.git(self.other, "add", "-A")
        self.git(self.other, "commit", "-q", "-m", name)
        self.git(self.other, "push", "-q", "origin", "HEAD:main")

    def hook(self, script):
        path = self.origin / "hooks/pre-receive"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def push(self, wrapper="", **env):
        path = os.environ["PATH"]
        if wrapper:  # a `git` that does something before each push
            bin_dir = self.dir / "bin"
            bin_dir.mkdir()
            (bin_dir / "git").write_text(f'#!/usr/bin/env bash\ncase " $* " in *" push "*)\n{wrapper}\n;; esac\n'
                                         f'exec "{shutil.which("git")}" "$@"\n')
            (bin_dir / "git").chmod(0o755)
            path = f"{bin_dir}{os.pathsep}{path}"
        output = self.dir / "output"
        output.write_text("")
        return subprocess.run(["bash", str(PUSH)], cwd=self.source, capture_output=True, text=True, env={
            **self.env, "PATH": path, "TOKEN": "t", "BRANCH": "main", "TAG": "1.0.0", "RUNNER_TEMP": str(self.dir / "temp"),
            "GITHUB_OUTPUT": str(output), "PUSH_WAIT": "0", **env})

    def log(self):
        return (self.dir / "temp/ci-work/prepare.log").read_text()

    def move_before_push(self, times):
        """The wrapper that lands one more commit before each of the first TIMES pushes."""
        real = shutil.which("git")
        return (f'n=$(cat "{self.dir}/count" 2>/dev/null || echo 0); echo $((n+1)) > "{self.dir}/count"\n'
                f'if test "$n" -lt {times}; then ( cd "{self.other}" && echo "$n" > "moved$n" && "{real}" add -A && '
                f'"{real}" -c user.name=t -c user.email=t@example.invalid commit -qm "moved $n" && '
                f'env -u GIT_CONFIG_COUNT "{real}" push -q origin HEAD:main ); fi')

    def assert_released(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + self.log())
        head = self.git(self.origin, "rev-parse", "main")
        self.assertEqual(self.git(self.origin, "tag", "-l", "--format=%(contents)", "1.0.0"), "Release 1.0.0")
        self.assertEqual(self.git(self.origin, "rev-parse", "1.0.0^{commit}"), head)
        self.assertIn(f"commit={head}", (self.dir / "output").read_text())
        self.assertEqual(self.git(self.origin, "show", "main:VERSION"), "1.0.0")
        self.assertEqual(self.git(self.origin, "log", "--format=%s", "main").splitlines().count("Prepare release 1.0.0"), 1)
        return self.git(self.origin, "log", "--format=%s", "main").splitlines()

    def assert_nothing_pushed(self, done, reason):
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn(reason, done.stderr)
        self.assertEqual(self.git(self.origin, "log", "--format=%s", "main").count("Prepare release"), 0)

    def test_an_unmoved_branch_is_pushed_at_once(self):
        self.assertEqual(self.assert_released(self.push())[1:], ["history", "VERSION"])

    def test_a_branch_that_moved_once_gets_the_commit_and_the_tag_on_its_new_head(self):
        self.move("late", "x\n")
        self.assertEqual(self.assert_released(self.push())[:2], ["Prepare release 1.0.0", "late"])

    def test_a_branch_that_moves_before_every_push_fails_after_five_attempts(self):
        done = self.push(self.move_before_push(99))
        self.assert_nothing_pushed(done, "main kept moving: 5 attempts")
        self.assertEqual((self.dir / "count").read_text().strip(), "5")
        self.assertEqual(self.git(self.origin, "tag"), "")

    def test_a_branch_that_moves_four_times_is_still_released(self):
        self.assertEqual(self.assert_released(self.push(self.move_before_push(4)))[:2], ["Prepare release 1.0.0", "moved 3"])

    def test_a_conflict_fails_and_names_the_file(self):
        self.move("VERSION", "9.9.9\n")
        self.assert_nothing_pushed(self.push(), "conflict in: VERSION")
        self.assertEqual(self.git(self.origin, "tag"), "")

    def test_an_existing_tag_fails_at_once_and_moves_nothing(self):
        self.git(self.other, "tag", "1.0.0")
        self.git(self.other, "push", "-q", "origin", "1.0.0")
        self.move("late", "x\n")
        self.assert_nothing_pushed(self.push(), "tag 1.0.0 already exists")
        self.assertNotIn("attempt 2", self.log())

    def test_another_refusal_fails_at_once(self):
        self.hook("echo 'branch rule' >&2\nexit 1\n")
        self.assert_nothing_pushed(self.push(), "the push was refused")
        self.assertNotIn("attempt 2", self.log())
        self.assertEqual(self.git(self.origin, "tag"), "")

    def test_nothing_to_stamp_tags_the_new_head(self):
        self.git(self.source, "checkout", "-q", "VERSION")
        self.move("late", "x\n")
        done = self.push()
        self.assertEqual(done.returncode, 0, done.stderr + self.log())
        self.assertEqual(self.git(self.origin, "rev-parse", "1.0.0^{commit}"), self.git(self.origin, "rev-parse", "main"))


class LocalPushTests(unittest.TestCase):
    """The same script on an own machine: no TOKEN, no runner variables, this machine's identity."""

    git, move = PushTests.git, PushTests.move

    def setUp(self):
        PushTests.setUp(self)
        shutil.rmtree(self.source)
        self.git(self.dir, "clone", "-q", "-b", "main", self.origin.as_uri(), str(self.source))
        (self.source / "VERSION").write_text("1.0.0\n")
        config = self.dir / "gitconfig"
        config.write_text("[user]\n\tname = Machine\n\temail = machine@example.invalid\n")
        runner = ("TOKEN", "RUNNER_TEMP", "GITHUB_OUTPUT")
        self.env = {**{k: v for k, v in self.env.items() if k not in runner}, "GIT_CONFIG_GLOBAL": str(config),
                    "TMPDIR": str(self.dir / "temp"), "BRANCH": "main", "TAG": "1.0.0", "PUSH_WAIT": "0"}

    def push(self):
        done = subprocess.run(["bash", str(PUSH)], cwd=self.source, env=self.env, capture_output=True, text=True)
        self.assertNotIn("::add-mask::", done.stdout + done.stderr)
        self.assertEqual(list((self.dir / "temp").glob("prepare.*")), [], "its temporary folder stays")
        return done

    def assert_released(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        head = self.git(self.origin, "rev-parse", "main")
        self.assertEqual(self.git(self.origin, "rev-parse", "1.0.0^{commit}"), head)
        self.assertEqual(done.stdout.splitlines()[-1], f"pushed main and 1.0.0 at {head}")
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%an %s", "main"), "Machine Prepare release 1.0.0")

    def test_a_release_uses_the_machines_identity_and_prints_to_stdout(self):
        self.assert_released(self.push())

    def test_a_moved_branch_gets_the_commit_on_its_new_head_and_the_history_stays_whole(self):
        self.move("late", "x\n")
        done = self.push()
        self.assert_released(done)
        self.assertIn("main moved to", done.stdout)
        self.assertEqual(self.git(self.source, "rev-parse", "--is-shallow-repository"), "false")

    def test_the_output_may_be_a_socket(self):
        ours, theirs = socket.socketpair()  # what Node gives a child process
        with ours, theirs:
            done = subprocess.run(["bash", str(PUSH)], cwd=self.source, env=self.env, stdout=theirs, stderr=theirs)
            theirs.close()
            said = ours.makefile().read()
        self.assertEqual(done.returncode, 0, said)
        self.assertIn("pushed main and 1.0.0 at", said)

    def test_a_tag_that_origin_has_is_refused_and_no_local_tag_stays(self):
        self.git(self.other, "tag", "1.0.0")
        self.git(self.other, "push", "-q", "origin", "1.0.0")
        done = self.push()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("tag 1.0.0 already exists", done.stderr)
        self.assertNotIn("Prepare release", self.git(self.origin, "log", "--format=%s", "main"))
        self.assertEqual(self.git(self.source, "tag"), "")

    def test_a_tag_of_this_checkout_is_refused_and_kept(self):
        self.git(self.source, "tag", "1.0.0")
        head = self.git(self.source, "rev-parse", "HEAD")
        done = self.push()
        self.assertIn("tag 1.0.0 already exists", done.stderr)
        self.assertEqual(self.git(self.source, "rev-parse", "1.0.0", "HEAD").split(), [head, head])


class SetVersionTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def stamp(self, version="1.2.3", build="", kind=""):
        env = {**os.environ, "CI_VERSION": version, "CI_BUILD_NUMBER": build, "CI_KIND": kind}
        return subprocess.run(["bash", str(SET_VERSION)], cwd=self.dir, env=env, capture_output=True, text=True)

    def write(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_pubspec_with_and_without_a_build_number(self):
        pubspec = self.write("pubspec.yaml", "name: app\nversion: 0.9.0+41\nenvironment:\n  sdk: ^3.0.0\n")
        self.assertEqual(self.stamp(build="42").returncode, 0)
        self.assertEqual(pubspec.read_text(), "name: app\nversion: 1.2.3+42\nenvironment:\n  sdk: ^3.0.0\n")
        self.assertEqual(self.stamp(version="1.2.4").returncode, 0)
        self.assertIn("version: 1.2.4+42\n", pubspec.read_text())

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_package_json(self):
        package = self.write("package.json", json.dumps({"name": "app", "version": "0.0.1", "private": True}))
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(json.loads(package.read_text()), {"name": "app", "version": "1.2.3", "private": True})

    def test_pyproject_project_table_only(self):
        pyproject = self.write("pyproject.toml", '[project]\nname = "app"\nversion = "0.1.0"\n\n[tool.other]\nversion = "9"\n')
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(pyproject.read_text(), '[project]\nname = "app"\nversion = "1.2.3"\n\n[tool.other]\nversion = "9"\n')

    def test_version_file(self):
        version = self.write("VERSION", "0.1.0\n")
        self.assertEqual(self.stamp(kind="dotnet").returncode, 0)
        self.assertEqual(version.read_text(), "1.2.3\n")

    def test_gradle_properties_replaced_and_added(self):
        props = self.write("gradle.properties", "org.gradle.jvmargs=-Xmx2g\nversionName=0.1.0\n")
        self.assertEqual(self.stamp(build="7").returncode, 0)
        self.assertEqual(props.read_text(), "org.gradle.jvmargs=-Xmx2g\nversionName=1.2.3\nversionCode=7\n")

    def test_the_projects_own_script_wins(self):
        self.write("pubspec.yaml", "version: 0.1.0\n")
        self.write(".ci/set-version.sh", 'printf "%s\\n" "$@" > args.txt\n')
        self.assertEqual(self.stamp(build="5").returncode, 0)
        self.assertEqual((self.dir / "args.txt").read_text(), "--version\n1.2.3\n--build-number\n5\n")
        self.assertEqual(self.stamp().returncode, 0)  # plain SemVer: the project script gets build number 0
        self.assertEqual((self.dir / "args.txt").read_text(), "--version\n1.2.3\n--build-number\n0\n")
        self.assertEqual((self.dir / "pubspec.yaml").read_text(), "version: 0.1.0\n")

    def test_nothing_to_stamp_is_fine(self):
        self.write("README.md", "hello\n")
        self.assertEqual(self.stamp().returncode, 0)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["README.md"])

    def test_bad_values_are_refused(self):
        self.assertNotEqual(self.stamp(version="1.2").returncode, 0)
        self.assertNotEqual(self.stamp(build="x1").returncode, 0)


if __name__ == "__main__":
    unittest.main()
