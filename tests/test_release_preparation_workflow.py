"""The project's version script gets a job of its own, away from the app key and the write token."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = ("python", "node", "dotnet", "xcode", "gradle")


def workflow(name):
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text(encoding="utf-8"))


def named(steps, name):
    return next(step for step in steps if step.get("name") == name)


class JobSeparationTests(unittest.TestCase):
    def setUp(self):
        self.jobs = workflow("prepare-release")["jobs"]
        self.version = workflow("prepare-release-version")

    def test_the_jobs_run_in_order_on_fresh_hosted_runners(self):
        self.assertEqual(list(self.jobs), ["read", "version", "publish"])
        self.assertEqual(self.jobs["version"]["needs"], "read")
        self.assertEqual(self.jobs["publish"]["needs"], "version")
        self.assertEqual(self.jobs["version"]["uses"], "./.github/workflows/prepare-release-version.yml")
        for job in (self.jobs["read"], self.jobs["publish"], self.version["jobs"]["script"]):
            self.assertEqual(job["runs-on"], "ubuntu-latest")

    def test_the_version_job_receives_only_the_key_of_its_source_archive(self):
        self.assertEqual(self.jobs["version"]["secrets"], {"SOURCE_KEY": "${{ needs.read.outputs.key }}"})
        on = self.version.get("on") or self.version[True]
        self.assertEqual(set(on["workflow_call"]["secrets"]), {"SOURCE_KEY"})
        self.assertEqual(self.version["permissions"], {"contents": "read"})
        script = self.version["jobs"]["script"]
        self.assertNotIn("permissions", script)
        text = yaml.safe_dump(script)
        self.assertEqual(set(re.findall(r"secrets\.([A-Za-z_]+)", text)), {"SOURCE_KEY"})
        for forbidden in ("github.token", "create-github-app-token", "SOURCE_APP", "RELEASE_PUSH_TOKEN"):
            self.assertNotIn(forbidden, text)

    def test_the_key_is_in_the_environment_of_the_decrypt_step_only(self):
        steps = self.version["jobs"]["script"]["steps"]
        self.assertEqual([s["name"] for s in steps if "secrets." in yaml.safe_dump(s)], ["Decrypt the source"])
        self.assertEqual(steps[-1]["name"], "Run the project's version script")
        self.assertIn("prepare_release.py version ", steps[-1]["run"])
        self.assertEqual(set(steps[-1]["env"]), {"REPOSITORY", "TAG", "PREPARATION"})

    def test_only_the_version_job_runs_the_script(self):
        for name in ("read", "publish"):
            runs = "\n".join(step.get("run", "") for step in self.jobs[name]["steps"])
            self.assertNotIn("prepare_release.py version", runs)
            self.assertNotIn("set-version", runs)

    def test_the_read_job_cannot_write_to_the_repository(self):
        token = named(self.jobs["read"]["steps"], "Prepare a read-only token for the one repository")
        self.assertEqual(token["with"]["permission-contents"], "read")
        self.assertEqual(token["with"]["repositories"], "${{ steps.admission.outputs.repository_name }}")
        self.assertNotIn("write", [value for step in self.jobs["read"]["steps"] for value in (step.get("with") or {}).values()])

    def test_the_publish_job_takes_nothing_from_earlier_jobs_but_the_reported_lines(self):
        steps = self.jobs["publish"]["steps"]
        text = yaml.safe_dump(self.jobs["publish"], width=1000)
        self.assertEqual(re.findall(r"needs\.[A-Za-z_.]+", text), ["needs.version.outputs.edits"])
        self.assertNotIn("artifact", text)
        self.assertNotIn("cache", text)
        helpers = steps[0]
        self.assertEqual(helpers["with"]["ref"], "${{ github.sha }}")
        source = named(steps, "Check out the authorized commit")
        self.assertEqual(source["with"]["ref"], "${{ fromJSON(inputs.preparation).source }}")
        self.assertFalse(source["with"]["persist-credentials"])
        self.assertEqual([s["name"] for s in steps if "RELEASE_PUSH_TOKEN" in (s.get("env") or {})], [steps[-1]["name"]])

    def test_both_privileged_jobs_admit_only_the_broker_before_minting_a_token(self):
        for name in ("read", "publish"):
            steps = self.jobs[name]["steps"]
            guard = named(steps, "Validate the release reservation and its sender")
            mint = next(s for s in steps if "create-github-app-token" in s.get("uses", ""))
            self.assertLess(steps.index(guard), steps.index(mint))
            self.assertNotIn("if", guard)
            self.assertEqual(guard["env"]["ACTOR_ID"], "${{ github.actor_id }}")
            self.assertEqual(guard["env"]["BROKER_ACTOR_ID"], "${{ vars.RELEASE_BROKER_ACTOR_ID }}")
            for check in ('test -n "${BROKER_ACTOR_ID}"\n', 'test "${ACTOR_ID}" = "${BROKER_ACTOR_ID}"\n',
                          'test "${GITHUB_REF}" = "refs/heads/${DEFAULT_BRANCH}"\n',
                          'test "${OPERATION}" = release\n', 'test "${IS_TAG}" = true\n', "prepare_release.py validate "):
                self.assertIn(check, guard["run"])


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class SourceHandOverTests(unittest.TestCase):
    def test_the_real_encrypt_and_decrypt_steps_round_trip_the_tree_without_git(self):
        encrypt = named(workflow("prepare-release")["jobs"]["read"]["steps"], "Encrypt the source for the version job")
        decrypt = named(workflow("prepare-release-version")["jobs"]["script"]["steps"], "Decrypt the source")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            read, version, temp = root / "read", root / "version", root / "temp"
            (read / "source/.git").mkdir(parents=True)
            (read / "source/.ci").mkdir()
            (read / "source/.git/config").write_text("private git metadata")
            (read / "source/VERSION").write_text("1.0.0\n")
            script = read / "source/.ci/set-version.sh"
            script.write_text("#!/bin/sh\n")
            script.chmod(0o755)
            version.mkdir()
            temp.mkdir()
            env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(root / "output"),
                   "COPYFILE_DISABLE": "1"}
            done = subprocess.run(["bash", "-c", encrypt["run"]], cwd=read, env=env, capture_output=True, text=True, check=True)
            key = (root / "output").read_text().strip().removeprefix("key=")
            self.assertRegex(key, r"\A[0-9a-f]{64}\Z")
            self.assertNotIn(key, done.stdout + done.stderr)
            encrypted = temp / "source.tar.enc"
            self.assertNotIn(b"1.0.0", encrypted.read_bytes())
            (temp / "release-preparation").mkdir()
            encrypted.rename(temp / "release-preparation/source.tar.enc")
            subprocess.run(["bash", "-c", decrypt["run"]], cwd=version, env={**env, "SOURCE_KEY": key}, check=True)
            self.assertEqual((version / "source/VERSION").read_text(), "1.0.0\n")
            self.assertTrue(os.access(version / "source/.ci/set-version.sh", os.X_OK))
            self.assertFalse((version / "source/.git").exists())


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
