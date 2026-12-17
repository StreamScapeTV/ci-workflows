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
        self.document = workflow("prepare-release")
        self.jobs = self.document["jobs"]

    def test_read_and_version_run_together_and_publish_after_both(self):
        self.assertEqual(list(self.jobs), ["read", "version", "publish"])
        self.assertNotIn("needs", self.jobs["read"])
        self.assertNotIn("needs", self.jobs["version"])
        self.assertEqual(self.jobs["publish"]["needs"], ["read", "version"])
        for job in self.jobs.values():
            self.assertEqual(job["runs-on"], "ubuntu-latest")

    def test_the_version_job_has_no_secrets_and_can_write_nothing(self):
        job = self.jobs["version"]
        self.assertEqual(job["permissions"], {"contents": "read", "actions": "read"})
        text = yaml.safe_dump(job)
        for forbidden in ("secrets", "create-github-app-token", "SOURCE_APP", "RELEASE_PUSH_TOKEN"):
            self.assertNotIn(forbidden, text)

    def test_the_script_runs_last_with_no_token_in_its_environment(self):
        script = self.jobs["version"]["steps"][-1]
        self.assertEqual(script["name"], "Run the project's version script")
        self.assertIn("prepare_release.py version ", script["run"])
        self.assertEqual(set(script["env"]), {"REPOSITORY", "TAG", "PREPARATION"})
        with_token = [s["name"] for s in self.jobs["version"]["steps"] if "github.token" in yaml.safe_dump(s)]
        self.assertEqual(with_token, ["Wait for the encrypted source"])

    def test_only_the_version_job_runs_the_script(self):
        for name in ("read", "publish"):
            runs = "\n".join(step.get("run", "") for step in self.jobs[name]["steps"])
            self.assertNotIn("prepare_release.py version", runs)
            self.assertNotIn("set-version", runs)

    def test_the_read_job_cannot_write_to_the_repository(self):
        self.assertEqual(self.jobs["read"]["permissions"], {"contents": "read", "actions": "read"})
        token = named(self.jobs["read"]["steps"], "Prepare a read-only token for the one repository")
        self.assertEqual(token["with"]["permission-contents"], "read")
        self.assertEqual(token["with"]["repositories"], "${{ steps.admission.outputs.repository_name }}")

    def test_no_job_or_step_output_can_carry_a_key(self):
        # Review of #1312: a re-run with debug logging prints step and job outputs.
        self.assertNotIn("outputs", self.jobs["read"])
        self.assertEqual(self.jobs["version"]["outputs"], {"edits": "${{ steps.script.outputs.edits }}"})
        self.assertEqual(self.jobs["publish"]["outputs"], {"source_sha": "${{ steps.publish.outputs.source_sha }}"})
        for job, step in (("read", "Encrypt the source for the version job"),
                          ("version", "Make the key pair for the source hand-over"), ("version", "Decrypt the source")):
            step = named(self.jobs[job]["steps"], step)
            self.assertNotIn("env", step)
            self.assertNotIn("id", step)
            for sink in ("GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_STEP_SUMMARY", "::", "echo", "set -x"):
                self.assertNotIn(sink, step["run"], (job, step["name"], sink))
        uploads = [s["with"]["path"] for job in self.jobs.values() for s in job["steps"]
                   if s.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertEqual(uploads, ["${{ runner.temp }}/release-preparation-source",
                                   "${{ runner.temp }}/release-preparation-public/public.pem"])

    def test_the_publish_job_takes_nothing_from_earlier_jobs_but_the_changed_file_names(self):
        steps = self.jobs["publish"]["steps"]
        text = yaml.safe_dump(self.jobs["publish"], width=1000)
        self.assertEqual(re.findall(r"needs\.[A-Za-z_.]+", text), ["needs.version.outputs.edits"])
        self.assertNotIn("artifact", text)
        self.assertNotIn("cache", text)
        self.assertEqual(steps[0]["with"]["ref"], "${{ github.sha }}")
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
    """Runs the workflow's own key, encrypt and decrypt steps, traced, as the two jobs on two runners."""

    def test_the_tree_arrives_and_no_key_is_printed_written_or_uploaded(self):
        jobs = workflow("prepare-release")["jobs"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            logs, temps = [], {}
            for job in ("read", "version"):
                temps[job] = root / job / "temp"
                temps[job].mkdir(parents=True)
            sinks = [root / name for name in ("output", "env", "summary")]
            for sink in sinks:
                sink.touch()

            def run(job, name):
                env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(temps[job]), "COPYFILE_DISABLE": "1",
                       "GITHUB_OUTPUT": str(sinks[0]), "GITHUB_ENV": str(sinks[1]), "GITHUB_STEP_SUMMARY": str(sinks[2])}
                done = subprocess.run(["bash", "-c", named(jobs[job]["steps"], name)["run"]], cwd=root / job, env=env,
                                      capture_output=True, text=True, check=True)
                logs.append(done.stdout + done.stderr)

            def artifact(source, destination):
                shutil.copytree(source, destination)

            source = root / "read/source"
            (source / ".git").mkdir(parents=True)
            (source / ".ci").mkdir()
            (source / ".git/config").write_text("private git metadata")
            (source / "VERSION").write_text("1.0.0 private-value\n")
            script = source / ".ci/set-version.sh"
            script.write_text("#!/bin/sh\n")
            script.chmod(0o755)

            run("version", "Make the key pair for the source hand-over")
            private = temps["version"] / "release-preparation-private/private.pem"
            private_key = private.read_bytes()
            public = temps["version"] / "release-preparation-public"
            self.assertEqual(os.listdir(public), ["public.pem"])
            self.assertNotIn(b"PRIVATE", (public / "public.pem").read_bytes())
            artifact(public, temps["read"] / "release-preparation-key")
            run("read", "Encrypt the source for the version job")
            handed = temps["read"] / "release-preparation-source"
            self.assertEqual(sorted(os.listdir(handed)), ["key.enc", "source.tar.enc"])

            (root / "private.pem").write_bytes(private_key)
            key = subprocess.check_output(["openssl", "pkeyutl", "-decrypt", "-inkey", str(root / "private.pem"),
                                           "-pkeyopt", "rsa_padding_mode:oaep", "-in", str(handed / "key.enc")])
            self.assertRegex(key.decode(), r"\A[0-9a-f]{64}\Z")
            for file in handed.iterdir():
                self.assertNotIn(key, file.read_bytes())
                self.assertNotIn(b"private-value", file.read_bytes())

            artifact(handed, temps["version"] / "release-preparation-source")
            run("version", "Decrypt the source")
            self.assertFalse(private.exists())
            received = root / "version/source"
            self.assertEqual((received / "VERSION").read_text(), "1.0.0 private-value\n")
            self.assertTrue(os.access(received / ".ci/set-version.sh", os.X_OK))
            self.assertFalse((received / ".git").exists())

            self.assertEqual(logs, ["", "", ""])
            self.assertEqual([sink.read_text() for sink in sinks], ["", "", ""])


class EntryWiringTests(unittest.TestCase):
    def test_every_caller_grants_what_the_called_jobs_ask_for(self):
        for ecosystem in ENTRIES:
            job = workflow(f"ci-{ecosystem}")["jobs"]["prepare"]
            self.assertEqual(job["permissions"], {"contents": "read", "actions": "read"}, ecosystem)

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
