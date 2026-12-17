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
        for ecosystem in ENTRIES:
            jobs = workflow(f"ci-{ecosystem}")["jobs"]
            prepared = {name for name in jobs if name == "prepare" or name.endswith("_prepared")}
            self.assertEqual(jobs["prepare"]["uses"], "./.github/workflows/prepare-release.yml")
            for name, job in jobs.items():
                if name in prepared:
                    self.assertIn("inputs.preparation != ''", job["if"], (ecosystem, name))
                elif name not in ("plan", "report"):
                    self.assertIn("inputs.preparation == ''", job["if"], (ecosystem, name))

    def test_no_ordinary_job_depends_on_a_prepared_job(self):
        for ecosystem in ENTRIES:
            for name, job in workflow(f"ci-{ecosystem}")["jobs"].items():
                if name == "report" or name == "prepare" or name.endswith("_prepared"):
                    continue
                needs = job.get("needs", [])
                for need in [needs] if isinstance(needs, str) else needs:
                    self.assertFalse(need == "prepare" or need.endswith("_prepared"), (ecosystem, name))

    def test_prepared_jobs_call_what_the_ordinary_jobs_call_with_the_same_secrets(self):
        for ecosystem in ENTRIES:
            jobs = workflow(f"ci-{ecosystem}")["jobs"]
            for name, job in jobs.items():
                if name.endswith("_prepared"):
                    ordinary = jobs[name.removesuffix("_prepared")]
                    self.assertEqual(job["uses"], ordinary["uses"], (ecosystem, name))
                    self.assertEqual(job["secrets"], ordinary["secrets"], (ecosystem, name))
                    added = {"expected_source_sha", "preparation"}
                    self.assertEqual({k: v for k, v in job["with"].items() if k not in added}, ordinary["with"], (ecosystem, name))

    def test_publishing_waits_for_the_tag_and_checks_its_commit(self):
        for ecosystem in ("python", "node", "dotnet"):
            job = workflow(f"ci-{ecosystem}")["jobs"]["release_prepared"]
            self.assertIn("prepare", job["needs"])
            self.assertIn(f"{ecosystem}_prepared", job["needs"])
            self.assertEqual(job["with"]["expected_source_sha"], "${{ needs.prepare.outputs.source_sha }}")
        self.assertIn("rehearsal_prepared", workflow("ci-dotnet")["jobs"]["release_prepared"]["needs"])
        for ecosystem in ("xcode", "gradle"):
            self.assertEqual(workflow(f"ci-{ecosystem}")["jobs"]["dispatch_prepared"]["needs"], "prepare")

    def test_ci_broker_sees_a_release_stage_only_when_the_job_runs(self):
        for ecosystem in ENTRIES:
            jobs = workflow(f"ci-{ecosystem}")["jobs"]
            job = jobs["release_prepared" if "release_prepared" in jobs else "dispatch_prepared"]
            self.assertEqual(job["name"], "${{ inputs.preparation != '' && 'release' || 'prepared' }}")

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
