"""Release routes take their runner from options.runner_label (ci-workflows #1240), like repository.yml and maven.yml.

android.yml (Play), apple.yml (TestFlight), apple-swiftpm.yml and apple-binary.yml each have a hosted `resolve_host`
job that runs ci_execution_class.py runner-label for the route's OS; the release job runs on its result. The label
comes from the agent runner; no workflow calls Agent State for it.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
spec = importlib.util.spec_from_file_location("ci_execution_class", ROOT / "scripts/ci/ci_execution_class.py")
execution = importlib.util.module_from_spec(spec)
spec.loader.exec_module(execution)

ORG = execution.ORGANIZATION
LISTED = f"{ORG}/" + sorted(n for n, c in execution.REPOSITORY_CLASS.items() if c == execution.HIGH_CAPACITY)[0]
OTHER = f"{ORG}/example-app"

# workflow -> (route job, host OS, the OS default a known label of the other OS gives, #1238).
ROUTES = {
    "apple.yml": ("execute", "macos", "macos-latest"),
    "android.yml": ("ci", "linux", "ubuntu-latest"),
    "apple-swiftpm.yml": ("publish", "macos", "macos-latest"),
    "apple-binary.yml": ("publish", "macos", "macos-latest"),
}
APPLE_RELEASE = ("apple.yml", "apple-swiftpm.yml", "apple-binary.yml")


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def resolve_step(name: str) -> dict:
    return next(s for s in workflow(name)["jobs"]["resolve_host"]["steps"] if s.get("id") == "host")


def pick(name: str, options):
    run = resolve_step(name)["run"]
    host_os = re.search(r"--host-os (\w+)", run).group(1)
    raw = options if isinstance(options, str) else json.dumps(options)
    return execution.runner_label(host_os, raw)


class RouteWiringTests(unittest.TestCase):
    def test_dual_store_request_selects_each_platform_host(self):
        self.assertEqual(pick("apple.yml", {"runner_label": "macos-latest"})[0], "macos-latest")
        self.assertEqual(pick("android.yml", {"runner_label": "macos-latest"})[0], "ubuntu-latest")

    def test_each_route_resolves_its_runner_from_the_request_options(self):
        for name, (job, host_os, _) in ROUTES.items():
            with self.subTest(workflow=name):
                document = workflow(name)
                declared = (document.get("on") or document[True])["workflow_call"]["inputs"]["request_options"]
                self.assertEqual((declared["type"], declared["required"], declared["default"]), ("string", False, "{}"))
                host = document["jobs"]["resolve_host"]
                self.assertEqual(host["runs-on"], "ubuntu-latest")
                self.assertEqual(host["outputs"]["runs_on"], "${{ steps.host.outputs.runs_on }}")
                step = resolve_step(name)
                self.assertEqual(step["env"]["REQUEST_OPTIONS"], "${{ inputs.request_options }}")
                self.assertIn(f'--host-os {host_os} --options "${{REQUEST_OPTIONS}}"', step["run"])
                self.assertIn("ci_execution_class.py runner-label", step["run"])
                self.assertIn("set -Eeuo pipefail", step["run"])
                self.assertNotIn("inputs.", step["run"], "no workflow input is interpolated into shell")
                route = document["jobs"][job]
                self.assertEqual(route["runs-on"], "${{ fromJSON(needs.resolve_host.outputs.runs_on) }}")
                needs = route["needs"] if isinstance(route["needs"], list) else [route["needs"]]
                self.assertIn("resolve_host", needs)

    def test_no_route_keeps_a_hard_coded_runner_except_the_device_attached_job(self):
        for name, (job, _, _) in ROUTES.items():
            self.assertNotIn("latest", workflow(name)["jobs"][job]["runs-on"], name)
        # The Android owner-attached physical-performance job needs the device on the owner's Mac, so it keeps its runner;
        # no caller reaches it: the dispatch only asks android.yml for the Play release.
        self.assertEqual(workflow("android.yml")["jobs"]["physical_performance"]["runs-on"], "macos-latest-xl")
        dispatch = workflow("central-ci-dispatch.yml")["jobs"]
        calls = [j for j in dispatch.values() if j.get("uses") == "./.github/workflows/android.yml"]
        self.assertEqual([c["with"]["test_profile"] for c in calls], ["play"])

    def test_no_route_has_a_fallback_runner(self):
        for name in ROUTES:
            with self.subTest(workflow=name):
                self.assertNotIn("--fallback-label", (WORKFLOWS / name).read_text())
                self.assertNotIn("TODO(#1238)", (WORKFLOWS / name).read_text())

    def test_callers_pass_the_request_options(self):
        dispatch = workflow("central-ci-dispatch.yml")["jobs"]
        self.assertEqual(dispatch["apple_release"]["with"]["request_options"], "${{ inputs.options }}")
        self.assertEqual(dispatch["android_release"]["with"]["request_options"], "${{ inputs.options }}")
        library = workflow("library-package-release.yml")["jobs"]
        self.assertEqual(library["apple_swiftpm"]["with"]["request_options"], "${{ inputs.request_options }}")

    def test_no_release_route_calls_agent_state_or_the_mirror(self):
        for name in ROUTES:
            text = (WORKFLOWS / name).read_text()
            for forbidden in ("MIRROR", "CF_ACCESS", "AGENT_STATE", "/rest/v1/"):
                self.assertNotIn(forbidden, text, f"{name}: {forbidden}")


class RouteRunnerTests(unittest.TestCase):
    def test_a_known_label_of_the_routes_os_is_the_runner(self):
        labels = {"macos": ("macos-latest", "macos-latest-xl"), "linux": ("ubuntu-latest", "ubuntu-latest-xl")}
        for name, (_, host_os, _) in ROUTES.items():
            for label in labels[host_os]:
                with self.subTest(workflow=name, label=label):
                    self.assertEqual(pick(name, {"runner_label": label, "product_target": "x"}),
                                     (label, execution.LABEL_HOST[label][1], "options"))
        # the label decides, also for a repository on the macOS allow-list
        self.assertEqual(pick("apple.yml", {"runner_label": "macos-latest"})[0], "macos-latest")
        self.assertEqual(pick("apple.yml", {"runner_label": "macos-latest-xl"})[0], "macos-latest-xl")

    def test_a_known_label_of_the_other_os_falls_back_to_the_routes_os_default(self):
        for name, (_, host_os, default) in ROUTES.items():
            other = "ubuntu-latest-xl" if host_os == "macos" else "macos-latest-xl"
            with self.subTest(workflow=name):
                self.assertEqual(pick(name, {"runner_label": other}),
                                 (default, execution.LABEL_HOST[default][1], "other-os"))

    def test_an_unknown_label_fails_the_route(self):
        for name in ROUTES:
            for value in ("self-hosted", "macos-latest-big", "", None, 7):
                with self.subTest(workflow=name, value=value), self.assertRaises(execution.RunnerLabelError):
                    pick(name, {"runner_label": value})

    def test_an_absent_label_fails_the_route(self):
        for name in ROUTES:
            for options in ({}, "", {"product_target": "x"}):
                with self.subTest(workflow=name, options=options), self.assertRaises(execution.RunnerLabelError) as caught:
                    pick(name, options)
                self.assertIn("options.runner_label is required", str(caught.exception))


class HostStepTests(unittest.TestCase):
    """ci-workflows #1299: runs-on is the admitted label itself, run through the real `host` step of the workflow."""

    def host_outputs(self, name: str, env: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "central-ci").symlink_to(ROOT)
            out = Path(tmp) / "out"
            done = subprocess.run(["bash", "-c", resolve_step(name)["run"]], cwd=tmp, capture_output=True, text=True,
                                  env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out), "PYTHONDONTWRITEBYTECODE": "1", **env})
            self.assertEqual(done.returncode, 0, done.stderr)
            return dict(line.split("=", 1) for line in out.read_text().splitlines())

    def test_the_admitted_label_is_the_runs_on_label(self):
        cases = {
            "repository.yml": [(label, host_os) for label, (host_os, _) in execution.LABEL_HOST.items()],
            "maven.yml": [(label, "macos") for label, (host_os, _) in execution.LABEL_HOST.items() if host_os == "macos"],
        }
        for name, labels in cases.items():
            for label, host_os in labels:
                with self.subTest(workflow=name, label=label):
                    values = self.host_outputs(name, {
                        "REQUEST_OPTIONS": json.dumps({"runner_label": label}), "SOURCE_REPOSITORY": OTHER,
                        "SOURCE_REF": "1.0.0", "SOURCE_IS_TAG": "true", "OPERATION": "test", "LEGACY_HOST_OS": host_os,
                        "PARENT": "library-package"})
                    self.assertEqual(json.loads(values["runs_on"]), [label])
                    self.assertEqual(values["host_class"], execution.LABEL_HOST[label][1])


if __name__ == "__main__":
    unittest.main()
