"""A release of a node, python or dotnet project builds its image and chart once, tests, then pushes exactly those (NS-51.8).

The steps of ci-pipeline.yml are run in their order with their own conditions, through the real stage runner, release action and
release script; docker, helm, npm and node are fakes that log their calls, and the Docker Hub login is only logged.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

from tests.test_ci_release import commit, source_repo, tools

ROOT = Path(__file__).resolve().parents[1]
STEPS = yaml.safe_load((ROOT / ".github/workflows/ci-pipeline.yml").read_text())["jobs"]["pipeline"]["steps"]
ACTION = yaml.safe_load((ROOT / "actions/ci-release/action.yml").read_text())["runs"]["steps"][0]
IMAGE_STEPS = ("Release: run the project's own build script before the image build", "Release: a clean checkout for the image build",
               "Run build", "Run test", "Release: clean the source tree for the image build")
OPTIONS = {"version": "1.2.3"}
DEFAULTS = {name: given.get("default", "") for name, given in
            yaml.safe_load((ROOT / "actions/ci-release/action.yml").read_text())["inputs"].items()}
# a project's own build that changes a tracked file and leaves an output
OWN = "echo changed > Dockerfile\nmkdir -p dist && touch dist/out\n"

NPM = """#!/usr/bin/env bash
echo "npm $*" >> "${FAKE_STATE}/calls"
if test "$1" = ci; then mkdir -p node_modules; fi
if test "$1" = test; then
  test -z "${FAKE_TEST_REPLACES_IMAGE:-}" || touch "${FAKE_STATE}/image-replaced"
  exit "${FAKE_TEST_CODE:-0}"
fi
"""


def part_of_the_job(step: dict) -> bool:
    name = step["name"]
    return name in IMAGE_STEPS or "Docker Hub" in name or "images and charts" in name


class Job:
    """One pipeline job of a node project: ``outcomes`` and ``outputs`` by step id, as the workflow's expressions read them."""

    def __init__(self, case: unittest.TestCase, stages: list, own_build: str = "", **env):
        self.stages, self.env, self.outcomes, self.outputs = stages, env, {}, {}
        self.tmp = Path(tempfile.mkdtemp())
        case.addCleanup(shutil.rmtree, self.tmp, True)
        files = {"package.json": '{"scripts": {"test": "true"}}', "package-lock.json": "{}"}
        source = source_repo(extra=files)
        shutil.move(source, self.tmp / "source")
        if own_build:
            own = self.tmp / "source/.ci/build.sh"
            own.parent.mkdir(exist_ok=True)
            own.write_text('#!/bin/sh\necho "own build" >> "${FAKE_STATE}/calls"\n' + own_build)
            own.chmod(0o755)
            subprocess.run(["git", "-C", str(self.tmp / "source"), "add", ".ci/build.sh"], check=True)
            commit(self.tmp / "source")
        (self.tmp / "central-ci").symlink_to(ROOT)
        self.bin, self.state = tools()
        for name, text in (("npm", NPM), ("node", "#!/bin/sh\necho v22.0.0\n")):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        (self.tmp / "runner/ci-work").mkdir(parents=True)

    def value(self, expression: str):
        """The subset of the workflow's expressions these steps use, evaluated as GitHub does."""
        text = expression.strip()
        text = re.sub(r"contains\(fromJSON\(inputs\.stages\), '(\w+)'\)", lambda m: repr(m.group(1) in self.stages), text)
        text = re.sub(r"contains\(fromJSON\('(\[[^']*\])'\), inputs\.kind\)", lambda m: repr('node' in m.group(1)), text)
        text = re.sub(r"fromJSON\(inputs\.options\)\.(\w+)", lambda m: repr(OPTIONS.get(m.group(1), "")), text)
        text = re.sub(r"steps\.(\w+)\.outputs\.(\w+)", lambda m: repr(self.outputs.get(m.group(1), {}).get(m.group(2), "")), text)
        text = re.sub(r"steps\.(\w+)\.outcome", lambda m: repr(self.outcomes.get(m.group(1), "")), text)
        known = {"inputs.kind": "node", "inputs.ref": "main", "inputs.is_tag": "false", "env.FLUTTER_TARGET": "",
                 "runner.temp": str(self.tmp / "runner")}
        for name, value in known.items():
            text = text.replace(name, repr(value))
        text = text.replace("!cancelled()", "True").replace("always()", "True").replace("&&", " and ").replace("||", " or ")
        return eval(re.sub(r"!(?!=)", " not ", text), {"__builtins__": {}})

    def expand(self, text) -> str:
        return re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(self.value(m.group(1))), str(text))

    def shell(self, script: str, env: dict) -> int:
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CI_", "GITHUB_"))}
        base.update(PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_STATE=str(self.state), KIND="node", GITHUB_WORKSPACE=str(self.tmp),
                    RUNNER_TEMP=str(self.tmp / "runner"), **self.env, **env)
        return subprocess.run(["bash", "-c", script], cwd=self.tmp, env=base, capture_output=True).returncode

    def action(self, step: dict) -> int:
        if step["uses"].endswith("dockerhub-read"):
            phase = step.get("with", {}).get("phase", "setup")
            with open(self.state / "calls", "a") as calls:
                calls.write(f"dockerhub {phase}\n")
            return int(phase == "setup" and "FAKE_LOGIN_FAILS" in self.env)
        given = {name: self.expand(value) for name, value in step["with"].items()}
        env = {}
        for name, value in ACTION["env"].items():
            wanted = value.split("inputs.")[1].split()[0]
            env[name] = given.get(wanted, DEFAULTS.get(wanted, ""))
        if given["phase"] == "publish":
            env.update(CI_REGISTRY_USERNAME="robot", CI_REGISTRY_TOKEN="made-up")
        env["GITHUB_ACTION_PATH"] = str(ROOT / "actions/ci-release")
        return self.shell(ACTION["run"], env)

    def run(self) -> list:
        for index, step in enumerate(STEPS):
            if not part_of_the_job(step):
                continue
            key = step.get("id", f"step{index}")
            if "if" in step and not self.value(step["if"].replace("${{", "").replace("}}", "")):
                self.outcomes[key] = "skipped"
                continue
            output = self.tmp / "output"
            output.write_text("")
            if step["name"] == "Release: tell whether Docker Hub reads are authenticated":
                code, _ = 0, output.write_text("has=true\n")
            elif "uses" in step:
                code = self.action(step)
            else:
                env = {name: self.expand(value) for name, value in step.get("env", {}).items()
                       if not re.search(r"steps\.setup|(?<!_)secrets[\[.]|env\.RELEASE_", value)}
                code = self.shell(step["run"], dict(env, GITHUB_OUTPUT=str(output)))
            self.outcomes[key] = "success" if code == 0 else "failure"
            self.outputs[key] = dict(line.split("=", 1) for line in output.read_text().splitlines())
        calls = self.state / "calls"
        return calls.read_text().splitlines() if calls.exists() else []


def short(calls: list) -> list:
    """The calls that tell the order: the logins, the one build, the tests and the pushes."""
    keep = ("dockerhub", "own build", "npm run build", "npm test", "docker build", "docker push", "helm push")
    return [name for call in calls for name in keep if call.startswith(name)]


ALL = ["build", "test", "release"]
PUSHES = ["docker push", "helm push", "docker push", "helm push"]
BUILDS = ["docker build", "docker build"]  # the two declared images


class ReleaseOfImages(unittest.TestCase):
    def test_the_images_are_built_once_before_the_tests_and_pushed_after_them(self):
        job = Job(self, ALL)
        calls = job.run()
        self.assertEqual(short(calls), ["dockerhub", "docker build", "docker build", "dockerhub", "npm test", *PUSHES])
        self.assertEqual([c for c in calls if c.startswith("dockerhub")], ["dockerhub setup", "dockerhub cleanup"])
        self.assertEqual(len([c for c in calls if c.startswith("docker build")]), 2)
        self.assertEqual(job.outputs["build"]["result"], "passed")
        self.assertEqual(job.outcomes["release_publish_images"], "success")
        self.assertIn("no script runs here", (job.tmp / "runner/ci-work/stage-build.log").read_text())
        self.assertIn("docker build", (job.tmp / "runner/ci-work/stage-build.log").read_text())

    def test_a_failed_image_build_or_login_is_a_failed_build_and_nothing_is_tested_or_pushed(self):
        for failure in ({"FAKE_BUILD_FAILS": "1"}, {"FAKE_LOGIN_FAILS": "1"}):
            with self.subTest(failure=failure):
                job = Job(self, ALL, **failure)
                calls = job.run()
                self.assertEqual(job.outputs["build"]["result"], "failed")
                self.assertFalse([c for c in calls if c.startswith(("npm", "docker push", "helm push"))], calls)
                self.assertEqual(len([c for c in calls if c.startswith("dockerhub setup")]), 1)

    def test_a_used_version_or_a_missing_secret_fails_the_build_and_builds_no_image(self):
        for check in ("release_guard", "release_secrets"):
            with self.subTest(check=check):
                job = Job(self, ALL, own_build=OWN)
                job.outcomes[check] = "failure"  # the two checks run before the steps of this job
                self.assertEqual(short(job.run()), [])
                self.assertEqual(job.outputs["build"]["result"], "failed")
                reason = "already published" if check == "release_guard" else "a secret ci.yaml names is missing"
                self.assertIn(reason, (job.tmp / "runner/ci-work/stage-build.log").read_text())

    def test_a_failed_test_pushes_nothing(self):
        calls = Job(self, ALL, FAKE_TEST_CODE="1").run()
        self.assertEqual(short(calls), ["dockerhub", "docker build", "docker build", "dockerhub", "npm test"])

    def test_an_image_that_is_not_the_one_built_is_not_pushed(self):
        job = Job(self, ALL, FAKE_TEST_REPLACES_IMAGE="1")
        calls = job.run()
        self.assertEqual(job.outcomes["release_publish_images"], "failure")
        self.assertFalse([c for c in calls if c.startswith(("docker push", "helm push"))])
        self.assertIn("image_id differs", (job.tmp / "runner/ci-work/stage-release.log").read_text())

    def test_a_projects_own_build_script_runs_first_then_the_image_build_then_the_tests(self):
        job = Job(self, ALL, own_build=OWN)
        calls = job.run()
        self.assertEqual(short(calls), ["own build", "dockerhub", *BUILDS, "dockerhub", "npm test", *PUSHES])
        self.assertEqual(job.outputs["build"]["result"], "passed")
        clean = job.tmp / "runner/ci-work/image-source"
        self.assertTrue(all(str(clean) in c for c in calls if c.startswith("docker build")), calls)
        self.assertEqual(((clean / "Dockerfile").read_text(), (clean / "dist").exists()), ("FROM scratch\n", False))
        self.assertTrue((job.tmp / "source/dist/out").exists(), "the tests keep what the script built")

    def test_a_failed_own_build_script_builds_no_image_and_pushes_nothing(self):
        job = Job(self, ALL, own_build="exit 1\n")
        self.assertEqual(short(job.run()), ["own build"])
        self.assertEqual(job.outputs["build"]["result"], "failed")

    def test_an_own_build_script_that_skips_leaves_the_image_build(self):
        calls = Job(self, ALL, own_build="exit 78\n").run()
        self.assertEqual(short(calls), ["own build", "dockerhub", *BUILDS, "dockerhub", "npm test", *PUSHES])

    def test_a_release_without_the_build_step_builds_the_images_in_the_release(self):
        calls = Job(self, ["test", "release"]).run()
        self.assertEqual(short(calls), ["npm test", "dockerhub", *BUILDS, *PUSHES, "dockerhub"])

    def test_a_request_that_is_no_release_keeps_its_commands(self):
        for own, built in (("", "npm run build"), ("exit 0\n", "own build")):
            with self.subTest(built=built):
                calls = Job(self, ["build", "test"], own_build=own).run()
                self.assertEqual(short(calls), [built, "npm test"])
                self.assertFalse([c for c in calls if c.startswith(("docker", "helm"))])


if __name__ == "__main__":
    unittest.main()
