"""Central broker preparation uses the existing shallow source checkout and keeps legacy releases separate."""
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


def workflow(name):
    return load(f".github/workflows/{name}.yml")


def named(steps, name):
    return next(step for step in steps if step.get("name") == name)


class ReleasePreparationWorkflowTests(unittest.TestCase):
    def test_only_broker_release_requests_admit_preparation(self):
        for ecosystem in ("python", "node", "dotnet", "xcode", "gradle"):
            with self.subTest(ecosystem=ecosystem):
                entry = workflow(f"ci-{ecosystem}")
                dispatch = (entry.get("on") or entry[True])["workflow_dispatch"]["inputs"]
                self.assertEqual(dispatch["preparation"]["default"], "")
                self.assertFalse(dispatch["preparation"]["required"])
                if ecosystem in ("xcode", "gradle"):
                    self.assertEqual(entry["jobs"]["dispatch"]["with"]["preparation"], "${{ inputs.preparation }}")
                    plan = workflow("central-ci-dispatch")["jobs"]["request"]
                else:
                    plan = entry["jobs"]["plan"]
                    self.assertEqual(entry["jobs"][ecosystem]["with"]["preparation"], "${{ inputs.preparation }}")
                    self.assertNotIn("preparation", entry["jobs"]["release"]["with"])
                    self.assertIn(f"needs.{ecosystem}.outputs.source_sha", entry["jobs"]["release"]["with"]["expected_source_sha"])
                guard = named(plan["steps"], "Validate broker release preparation")
                self.assertIn("inputs.preparation != ''", guard["if"])
                self.assertEqual(guard["env"]["ACTOR_ID"], "${{ github.actor_id }}")
                self.assertEqual(guard["env"]["BROKER_ACTOR_ID"], "${{ vars.RELEASE_BROKER_ACTOR_ID }}")
                self.assertIn('test -n "${BROKER_ACTOR_ID}"\n', guard["run"])
                self.assertIn('test "${ACTOR_ID}" = "${BROKER_ACTOR_ID}"', guard["run"])
                self.assertIn('test "${GITHUB_REF}" = "refs/heads/${DEFAULT_BRANCH}"', guard["run"])
                self.assertIn('test "${OPERATION}" = release\n', guard["run"])
                self.assertIn('test "${IS_TAG}" = true\n', guard["run"])
                self.assertIn("--validate-only", guard["run"])

    def test_common_action_prepares_only_after_source_admission_before_registry_auth(self):
        setup = load("actions/ci-setup/action.yml")
        steps = setup["runs"]["steps"]
        checkout = named(steps, "Check out exact repository source")
        prepare = named(steps, "Prepare the reserved release in the existing source checkout")
        self.assertEqual(checkout["with"]["fetch-depth"], 1)
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertIn("fromJSON(inputs.preparation).source", named(steps, "Resolve exact repository source ref")["env"]["REQUESTED_REF"])
        self.assertLess(steps.index(checkout), steps.index(prepare))
        self.assertLess(steps.index(prepare), steps.index(named(steps, "Configure ephemeral Git and registry authentication")))
        self.assertIn("inputs.preparation != ''", prepare["if"])
        self.assertEqual(prepare["with"]["source"], checkout["with"]["path"])
        self.assertIn("steps.prepare.outputs.source_sha", setup["outputs"]["source_sha"]["value"])
        action = load("actions/prepare-release/action.yml")["runs"]["steps"]
        self.assertEqual([step["id"] for step in action], ["admission", "version", "token", "prepare"])
        self.assertIn("--apply-version", action[1]["run"])
        self.assertIn("--validate-only", action[0]["run"])
        self.assertIn('test "$(git -C "${SOURCE}" rev-parse HEAD)"', action[0]["run"])
        self.assertEqual(action[2]["with"]["permission-contents"], "write")
        self.assertEqual(action[2]["with"]["repositories"], "${{ steps.admission.outputs.repository_name }}")
        self.assertEqual(action[3]["env"]["RELEASE_PUSH_TOKEN"], "${{ steps.token.outputs.token }}")
        self.assertFalse(any("RELEASE_PUSH_TOKEN" in step.get("env", {}) for step in action[:3]))

    def test_restored_release_routes_prepare_once_per_initial_checkout(self):
        dispatch = workflow("central-ci-dispatch")["jobs"]
        self.assertNotIn("preparation", dispatch["repository"]["with"])
        self.assertNotIn("preparation", dispatch["push_relay_release"]["with"])
        for route in ("repository_release", "apple_release", "android_release", "library_package_release"):
            self.assertEqual(dispatch[route]["with"]["preparation"], "${{ inputs.preparation }}")
        for name, checkout_name in (("repository-plan", "Check out exact repository source for plan selection"),
                                    ("library-package-release", "Check out exact tagged source")):
            steps = workflow(name)["jobs"]["plan"]["steps"]
            checkout = named(steps, checkout_name)
            prepare = named(steps, "Prepare the reserved release in the existing source checkout")
            self.assertIn("fromJSON(inputs.preparation).source", checkout["with"]["ref"])
            self.assertEqual(checkout["with"]["fetch-depth"], 1)
            self.assertEqual(checkout["with"]["path"], prepare["with"]["source"])
            self.assertLess(steps.index(checkout), steps.index(prepare))
        for name, job, identity in (("apple", "execute", "Resolve observed source SHA"),
                                    ("android", "ci", "Resolve observed product source SHA")):
            steps = workflow(name)["jobs"][job]["steps"]
            checkout = named(steps, "Check out source")
            approve = named(steps, "Validate broker release preparation before write access")
            version = named(steps, "Run the project's version script without write credentials")
            self.assertIn("--apply-version", version["run"])
            self.assertNotIn("token", str(version["env"]).lower())
            token = named(steps, "Prepare repository-scoped release write token")
            prepare = named(steps, "Prepare the reserved release in the existing source checkout")
            self.assertIn("fromJSON(inputs.preparation).source", checkout["with"]["ref"])
            self.assertEqual(checkout["with"]["fetch-depth"], 1)
            for previous, following in ((checkout, approve), (approve, version), (version, token), (token, prepare), (prepare, named(steps, identity))):
                self.assertLess(steps.index(previous), steps.index(following))
            self.assertEqual(token["with"]["permission-contents"], "write")
            self.assertEqual(token["with"]["repositories"], "${{ steps.preparation_admission.outputs.repository_name }}")
            self.assertEqual(prepare["env"]["RELEASE_PUSH_TOKEN"], "${{ steps.preparation_token.outputs.token }}")
            for step in steps:
                if step.get("id", "").startswith("mobile_bump") or step.get("name", "").startswith("Report post-publication"):
                    self.assertIn("inputs.preparation == ''", step["if"], step["name"])

    def test_rehearsal_and_release_reuse_exact_prepared_tag(self):
        for name in ("ci-dotnet-rehearsal-stage", "ci-oci-release-stage"):
            jobs = workflow(name)["jobs"]
            steps = next(iter(jobs.values()))["steps"]
            setup = next(step for step in steps if step.get("id") == "setup")
            verify = named(steps, "Verify the prepared release tag source")
            self.assertEqual(setup["with"]["ref"], "${{ inputs.ref }}")
            self.assertIn("inputs.expected_source_sha != ''", verify["if"])
            self.assertLess(steps.index(setup), steps.index(verify))
            self.assertEqual(verify["env"]["OBSERVED_SOURCE_SHA"], "${{ steps.setup.outputs.source_sha }}")


if __name__ == "__main__":
    unittest.main()
