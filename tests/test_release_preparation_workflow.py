"""The project's version script runs before the write token exists; the push uses a new helper copy and a new clone."""
import os
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = ("python", "node", "dotnet", "xcode", "gradle")


def workflow(name):
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8"))


def named(steps, name):
    return next(step for step in steps if step.get("name") == name)


class PrepareJobTests(unittest.TestCase):
    def setUp(self):
        self.jobs = workflow("prepare-release")["jobs"]
        self.steps = self.jobs["prepare"]["steps"]

    def test_one_job_and_one_output(self):
        self.assertEqual(list(self.jobs), ["prepare"])
        self.assertEqual(self.jobs["prepare"]["outputs"], {"source_sha": "${{ steps.publish.outputs.source_sha }}"})

    def test_the_script_runs_before_the_write_token_exists_and_sees_no_token(self):
        script = named(self.steps, "Run the project's version script")
        write = named(self.steps, "Prepare the write token for the one repository")
        self.assertLess(self.steps.index(script), self.steps.index(write))
        self.assertEqual(set(script["env"]), {"REPOSITORY", "TAG", "PREPARATION"})
        self.assertIn("prepare_release.py version ", script["run"])
        self.assertEqual(write["with"]["permission-contents"], "write")
        self.assertEqual(write["with"]["repositories"], "${{ steps.admission.outputs.repository_name }}")
        tokens = [s["name"] for s in self.steps if "steps.write_token" in yaml.safe_dump(s)]
        self.assertEqual(tokens, ["Commit the version change if there is one and push the branch and the tag together"])

    def test_the_push_uses_a_new_helper_copy_and_a_new_clone(self):
        names = [s["name"] for s in self.steps]
        publish = named(self.steps, names[-1])
        self.assertIn("central-ci-publish/scripts/ci/prepare_release.py publish --source publish-source", publish["run"])
        fresh = named(self.steps, "Check out a new copy of the Central CI helpers")
        clone = named(self.steps, "Check out a new clone of the authorized commit")
        self.assertEqual((fresh["with"]["path"], clone["with"]["path"]), ("central-ci-publish", "publish-source"))
        self.assertLess(names.index("Run the project's version script"), names.index(fresh["name"]))
        self.assertLess(names.index(clone["name"]), names.index(publish["name"]))
        self.assertEqual(clone["with"]["ref"], "${{ fromJSON(inputs.preparation).source }}")
        self.assertFalse(clone["with"]["persist-credentials"])
        self.assertEqual(set(publish["env"]), {"REPOSITORY", "TAG", "PREPARATION", "RELEASE_PUSH_TOKEN"})

    def test_the_source_is_read_with_a_read_only_token_at_depth_one(self):
        token = named(self.steps, "Prepare a read-only token for the one repository")
        self.assertEqual(token["with"]["permission-contents"], "read")
        checkout = named(self.steps, "Check out the authorized commit")
        self.assertEqual((checkout["with"]["fetch-depth"], checkout["with"]["path"]), (1, "source"))
        self.assertFalse(checkout["with"]["persist-credentials"])

    def test_the_sender_is_admitted_before_any_token_is_minted(self):
        guard = named(self.steps, "Validate the release reservation and its sender")
        first_token = next(s for s in self.steps if "create-github-app-token" in s.get("uses", ""))
        self.assertLess(self.steps.index(guard), self.steps.index(first_token))
        self.assertEqual(guard["env"]["ACTOR_ID"], "${{ github.actor_id }}")
        self.assertEqual(guard["env"]["BROKER_ACTOR_ID"], "${{ vars.RELEASE_BROKER_ACTOR_ID }}")
        for check in ('test -n "${BROKER_ACTOR_ID}"\n', 'test "${ACTOR_ID}" = "${BROKER_ACTOR_ID}"\n',
                      'test "${GITHUB_REF}" = "refs/heads/${DEFAULT_BRANCH}"\n',
                      'test "${OPERATION}" = release\n', 'test "${IS_TAG}" = true\n', "prepare_release.py validate "):
            self.assertIn(check, guard["run"])

    def test_nothing_is_uploaded_or_printed(self):
        text = yaml.safe_dump(self.jobs["prepare"])
        for sink in ("upload-artifact", "download-artifact", "actions/cache", "echo ", "set -x", "GITHUB_STEP_SUMMARY"):
            self.assertNotIn(sink, text)


class EntryWiringTests(unittest.TestCase):
    def test_prepared_jobs_run_only_with_preparation_and_ordinary_jobs_only_without(self):
        for name in ("ci-ecosystem", "ci-gradle", "ci-xcode"):
            jobs = workflow(name)["jobs"]
            self.assertEqual(jobs["prepare"]["uses"], "./.github/workflows/prepare-release.yml")
            for job_name, job in jobs.items():
                if job_name == "prepare" or job_name.endswith("_prepared"):
                    self.assertIn("inputs.preparation != ''", job["if"], (name, job_name))
                    if job_name != "prepare" and "release" in job_name:
                        self.assertIn("prepare", job["needs"])
                elif job_name != "plan":
                    self.assertIn("inputs.preparation == ''", job["if"], (name, job_name))
                    needs = job.get("needs", [])
                    self.assertFalse([n for n in ([needs] if isinstance(needs, str) else needs)
                                      if n == "prepare" or n.endswith("_prepared")], (name, job_name))
        release = workflow("ci-ecosystem")["jobs"]["release_prepared"]
        self.assertEqual(release["with"]["expected_source_sha"], "${{ needs.prepare.outputs.source_sha }}")

    def test_prepared_mobile_releases_skip_the_post_publication_bump(self):
        dispatch = workflow("central-ci-dispatch")["jobs"]
        for route in ("apple_release", "android_release"):
            self.assertEqual(dispatch[route]["with"]["preparation"], "${{ inputs.preparation }}")
        for name, job in (("apple", "execute"), ("android", "ci")):
            bumps = [step for step in workflow(name)["jobs"][job]["steps"]
                     if step.get("id", "").startswith("mobile_bump") or step.get("name", "").startswith("Report post-publication")]
            self.assertGreaterEqual(len(bumps), 9)
            for step in bumps:
                self.assertIn("inputs.preparation == ''", step["if"], step["name"])


if __name__ == "__main__":
    unittest.main()
