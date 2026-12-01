"""Release routes take their runner from options.runner_label (ci-workflows #1240), like repository.yml and maven.yml.

android.yml (Play), apple.yml (TestFlight), apple-swiftpm.yml and apple-binary.yml each have a hosted `resolve_host`
job that runs ci_execution_class.py runner-label for the route's OS; the release job runs on its result. The label
comes from the agent runner; no workflow calls Agent State.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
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

# workflow -> (route job, host OS, the runner the route uses when no usable label arrives, for each repository).
# The Apple release jobs default to macos-latest-xl, the owner's self-hosted Mac, for every repository (owner, #1240).
ROUTES = {
    "apple.yml": ("execute", "macos", {OTHER: "macos-latest-xl", LISTED: "macos-latest-xl"}),
    "android.yml": ("ci", "linux", {OTHER: "ubuntu-latest", LISTED: "ubuntu-latest"}),
    "apple-swiftpm.yml": ("publish", "macos", {OTHER: "macos-latest-xl", LISTED: "macos-latest-xl"}),
    "apple-binary.yml": ("publish", "macos", {OTHER: "macos-latest-xl", LISTED: "macos-latest-xl"}),
}
APPLE_RELEASE = ("apple.yml", "apple-swiftpm.yml", "apple-binary.yml")


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def resolve_step(name: str) -> dict:
    return next(s for s in workflow(name)["jobs"]["resolve_host"]["steps"] if s.get("id") == "host")


def pick(name: str, repository: str, options):
    run = resolve_step(name)["run"]
    host_os = re.search(r"--host-os (\w+)", run).group(1)
    fallback = re.search(r"--fallback-label ([\w-]+)", run)
    raw = options if isinstance(options, str) else json.dumps(options)
    return execution.runner_label(repository, host_os, raw, fallback.group(1) if fallback else "")


class RouteWiringTests(unittest.TestCase):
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

    def test_the_apple_release_jobs_default_to_the_self_hosted_mac_never_a_hosted_runner(self):
        for name in APPLE_RELEASE:
            with self.subTest(workflow=name):
                self.assertIn("--fallback-label macos-latest-xl)", resolve_step(name)["run"])
                for repository in (OTHER, LISTED, f"{ORG}/iptv-apple"):
                    for options in ("{}", {"runner_label": "ubuntu-latest"}, {"runner_label": "ubuntu-latest-xl"}, {"product_target": "x"}):
                        self.assertEqual(pick(name, repository, options)[0], "macos-latest-xl", (repository, options))
        # no Apple release job has a hosted macOS label in runs-on, and the only macos-latest-xl source is the default
        for name in APPLE_RELEASE:
            self.assertNotRegex((WORKFLOWS / name).read_text(), r"runs-on:[^\n]*macos-latest(?!-xl)")
        # a label Agent State sends is still used as sent
        self.assertEqual(pick("apple.yml", OTHER, {"runner_label": "macos-latest"})[:3], ("macos-latest", "macos-hosted", "options"))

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
                    self.assertEqual(pick(name, OTHER, {"runner_label": label, "product_target": "x"}),
                                     (label, execution.LABEL_HOST[label][1], "options"))
        # the label decides, also for a repository on the macOS allow-list
        self.assertEqual(pick("apple.yml", LISTED, {"runner_label": "macos-latest"})[0], "macos-latest")
        self.assertEqual(pick("apple.yml", OTHER, {"runner_label": "macos-latest-xl"})[0], "macos-latest-xl")

    def test_a_known_label_of_the_other_os_falls_back_to_the_routes_os_default(self):
        for name, (_, host_os, old) in ROUTES.items():
            other = "ubuntu-latest-xl" if host_os == "macos" else "macos-latest-xl"
            for repository, runner in old.items():
                with self.subTest(workflow=name, repository=repository):
                    self.assertEqual(pick(name, repository, {"runner_label": other}),
                                     (runner, execution.LABEL_HOST[runner][1], "other-os"))

    def test_an_unknown_label_fails_the_route(self):
        for name in ROUTES:
            for value in ("self-hosted", "macos-latest-big", "", None, 7):
                with self.subTest(workflow=name, value=value), self.assertRaises(execution.RunnerLabelError):
                    pick(name, OTHER, {"runner_label": value})

    def test_an_absent_label_keeps_the_runner_the_route_had_before(self):
        # TODO(#1238): the fallback goes when options.runner_label becomes required.
        for name, (_, _, old) in ROUTES.items():
            for repository, runner in old.items():
                for options in ({}, "", {"product_target": "x"}):
                    with self.subTest(workflow=name, repository=repository, options=options):
                        self.assertEqual(pick(name, repository, options),
                                         (runner, execution.LABEL_HOST[runner][1], "fallback"))


if __name__ == "__main__":
    unittest.main()
