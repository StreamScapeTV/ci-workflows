from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/maven.yml"


class MavenWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.resolve = self.workflow["jobs"]["resolve_host"]
        self.job = self.workflow["jobs"]["publish"]

    def step(self, name: str) -> dict:
        return next(step for step in self.job["steps"] if step.get("name") == name)

    def resolve_step(self, name: str) -> dict:
        return next(step for step in self.resolve["steps"] if step.get("name") == name)

    def test_source_admission_and_fixed_wrapper_contract(self) -> None:
        checkout = self.step("Check out source")
        self.assertEqual(checkout["with"]["repository"], "${{ inputs.repository || github.repository }}")
        self.assertEqual(
            checkout["with"]["ref"],
            "${{ inputs.source_is_tag && format('refs/tags/{0}', inputs.ref) || inputs.ref || github.sha }}",
        )
        self.assertFalse(checkout["with"]["persist-credentials"])

        identity = self.step("Resolve observed source SHA")
        self.assertEqual(identity["env"]["DIRECT_CALLER"], "${{ inputs.repository == '' && inputs.ref == '' }}")
        self.assertIn('test "${source_sha}" = "${CALLER_SHA}"', identity["run"])

        validate = self.step("Validate fixed Maven wrapper")["run"]
        self.assertIn('wrapper="scripts/ci/run-maven-publication.sh"', validate)
        self.assertIn('test ! -L "${wrapper}"', validate)
        self.assertIn('git ls-files --error-unmatch -- "${wrapper}"', validate)

        context = self.step("Validate Maven release context")
        self.assertEqual(context["env"]["CI_MAVEN_BUILD_NUMBER"], "${{ inputs.build_number }}")
        self.assertNotIn("CI_MAVEN_SOURCE_REF", context["env"])

        commands = self.step("Run fixed Maven publication profile")
        self.assertEqual(commands["env"]["CI_MAVEN_PROFILE"], "publish")
        self.assertEqual(commands["env"]["CI_MAVEN_BUILD_NUMBER"], "${{ inputs.build_number }}")
        self.assertEqual(commands["env"]["CI_MAVEN_SOURCE_SHA"], "${{ steps.source_identity.outputs.source_sha }}")
        self.assertIn(
            'run_logged maven-publish "${{ steps.maven_bash.outputs.executable }}" scripts/ci/run-maven-publication.sh',
            commands["run"],
        )
        self.assertNotIn("bash -lc", commands["run"])

    def test_macos_maven_resolves_verified_modern_bash_before_wrapper(self) -> None:
        names = [step.get("name") for step in self.job["steps"]]
        self.assertLess(
            names.index("Resolve modern Bash for Maven publication"),
            names.index("Run fixed Maven publication profile"),
        )
        resolver = self.step("Resolve modern Bash for Maven publication")
        self.assertEqual(resolver["id"], "maven_bash")
        self.assertEqual(resolver["env"], {"CI_MAVEN_RUNNER_OS": "${{ runner.os }}"})
        script = resolver["run"]
        self.assertIn('test "${bash_major}" -ge 4', script)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            output = root / "github-output"
            marker = root / "brew-marker"
            prefix = root / "homebrew-bash"
            real_bash = shutil.which("bash")
            self.assertIsNotNone(real_bash)

            brew = fake_bin / "brew"
            brew.write_text(
                """#!/bin/sh
set -eu
case "$1:$2" in
  list:--versions)
    test "$3" = bash
    if test -x "$FAKE_BASH_PREFIX/bin/bash"; then
      printf 'bash 5 fixture\\n'
      exit 0
    fi
    exit 1
    ;;
  install:bash)
    mkdir -p "$FAKE_BASH_PREFIX/bin"
    ln -sf "$REAL_BASH" "$FAKE_BASH_PREFIX/bin/bash"
    printf 'install\\n' >> "$BREW_MARKER"
    ;;
  --prefix:bash)
    printf '%s\\n' "$FAKE_BASH_PREFIX"
    ;;
  *)
    exit 96
    ;;
esac
""",
                encoding="utf-8",
            )
            brew.chmod(0o755)

            base_env = {
                **os.environ,
                "PATH": f"{fake_bin}:/usr/bin:/bin",
                "FAKE_BASH_PREFIX": str(prefix),
                "REAL_BASH": real_bash,
                "BREW_MARKER": str(marker),
                "GITHUB_OUTPUT": str(output),
            }

            output.write_text("", encoding="utf-8")
            linux = subprocess.run(
                ["bash", "-c", script],
                env={**base_env, "CI_MAVEN_RUNNER_OS": "Linux"},
                capture_output=True,
                text=True,
            )
            self.assertEqual(linux.returncode, 0, linux.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), "executable=bash\n")
            self.assertFalse(marker.exists())

            output.write_text("", encoding="utf-8")
            macos = subprocess.run(
                ["bash", "-c", script],
                env={**base_env, "CI_MAVEN_RUNNER_OS": "macOS"},
                capture_output=True,
                text=True,
            )
            self.assertEqual(macos.returncode, 0, macos.stderr)
            modern_bash = prefix / "bin/bash"
            self.assertTrue(modern_bash.exists())
            self.assertEqual(marker.read_text(encoding="utf-8"), "install\n")
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                f"executable={modern_bash}\n",
            )

            modern_bash.unlink()
            modern_bash.write_text("#!/bin/sh\nprintf '3'\n", encoding="utf-8")
            modern_bash.chmod(0o755)
            output.write_text("", encoding="utf-8")
            outdated = subprocess.run(
                ["bash", "-c", script],
                env={**base_env, "CI_MAVEN_RUNNER_OS": "macOS"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(outdated.returncode, 0)
            self.assertIn("Bash 4 or newer", outdated.stderr)

            modern_bash.write_text("#!/bin/sh\nprintf 'unknown'\n", encoding="utf-8")
            modern_bash.chmod(0o755)
            output.write_text("", encoding="utf-8")
            unknown = subprocess.run(
                ["bash", "-c", script],
                env={**base_env, "CI_MAVEN_RUNNER_OS": "macOS"},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(unknown.returncode, 0)
            self.assertIn("Modern Bash version could not be verified", unknown.stderr)

            output.write_text("", encoding="utf-8")
            unavailable = subprocess.run(
                ["bash", "-c", script],
                env={
                    **os.environ,
                    "PATH": "/usr/bin:/bin",
                    "GITHUB_OUTPUT": str(output),
                    "CI_MAVEN_RUNNER_OS": "macOS",
                },
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(unavailable.returncode, 0)
            self.assertIn("Homebrew is unavailable", unavailable.stderr)

    def test_build_number_is_bounded_and_reaches_wrapper_unchanged(self) -> None:
        context = self.step("Validate Maven release context")
        context_script = context["run"]
        for value in ("253", "Build.253+rc_1"):
            completed = subprocess.run(
                ["bash", "-c", context_script],
                env={**os.environ, "CI_MAVEN_BUILD_NUMBER": value},
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
        for value in ("", "with space", "../escape", "x" * 65):
            completed = subprocess.run(
                ["bash", "-c", context_script],
                env={**os.environ, "CI_MAVEN_BUILD_NUMBER": value},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(completed.returncode, 0)

        commands = self.step("Run fixed Maven publication profile")
        script = commands["run"].replace("${{ steps.maven_bash.outputs.executable }}", "bash")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            wrapper = root / "scripts/ci/run-maven-publication.sh"
            wrapper.parent.mkdir(parents=True)
            wrapper.write_text(
                '#!/usr/bin/env bash\nprintf "%s" "$CI_MAVEN_BUILD_NUMBER" > "$CAPTURE"\n',
                encoding="utf-8",
            )
            capture = root / "captured.txt"
            ci_log = root / "ci.log"
            evidence = root / "evidence"
            result = root / "result.json"
            value = "Build.253+rc_1"
            completed = subprocess.run(
                ["bash", "-c", script],
                cwd=root,
                env={
                    **os.environ,
                    "CI_LOG": str(ci_log),
                    "CI_MAVEN_BUILD_NUMBER": value,
                    "CI_MAVEN_EVIDENCE_DIR": str(evidence),
                    "CI_MAVEN_RESULT_FILE": str(result),
                    "CAPTURE": str(capture),
                },
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(capture.read_text(), value)

    def test_publication_credentials_fail_closed_before_wrapper(self) -> None:
        credentials = self.step("Validate fixed Maven publication credentials")
        self.assertEqual(
            credentials["env"],
            {
                "CI_MAVEN_PUBLISH_USERNAME": "${{ secrets.MAVEN_PUBLISH_USERNAME }}",
                "CI_MAVEN_PUBLISH_TOKEN": "${{ secrets.MAVEN_PUBLISH_TOKEN }}",
                "CI_MAVEN_READ_TOKEN": "${{ secrets.MAVEN_READ_TOKEN }}",
            },
        )
        script = credentials["run"]
        values = {
            "CI_MAVEN_PUBLISH_USERNAME": "forgejo-user",
            "CI_MAVEN_PUBLISH_TOKEN": "publish-secret-value",
            "CI_MAVEN_READ_TOKEN": "read-secret-value",
        }
        success = subprocess.run(["bash", "-c", script], env={**os.environ, **values}, capture_output=True, text=True)
        self.assertEqual(success.returncode, 0, success.stderr)
        for missing in values:
            env = {**os.environ, **values, missing: ""}
            failed = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(missing, failed.stderr)
            for secret in values.values():
                self.assertNotIn(secret, failed.stdout + failed.stderr)

    def test_wrapper_validation_executes_fail_closed(self) -> None:
        script = self.step("Validate fixed Maven wrapper")["run"]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            wrapper = root / "scripts/ci/run-maven-publication.sh"
            wrapper.parent.mkdir(parents=True)

            missing = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)

            wrapper.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            untracked = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True, text=True)
            self.assertNotEqual(untracked.returncode, 0)

            wrapper.unlink()
            target = root / "wrapper-target.sh"
            target.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            wrapper.symlink_to(target)
            symlink = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True, text=True)
            self.assertNotEqual(symlink.returncode, 0)

            wrapper.unlink()
            wrapper.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
            subprocess.run(["git", "add", "scripts/ci/run-maven-publication.sh"], cwd=root, check=True)
            tracked = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True, text=True)
            self.assertEqual(tracked.returncode, 0, tracked.stderr)

    def test_publication_always_uses_fixed_private_git_boundary(self) -> None:
        names = [step.get("name") for step in self.job["steps"]]
        self.assertNotIn("Resolve optional private-Git scope", names)
        network = self.step("Connect to private Git service")
        self.assertNotIn("if", network)
        self.assertEqual(network["uses"], "StreamScapeTV/ci-workflows/actions/private-git@main")
        self.assertEqual(
            network["env"],
            {
                "TS_OAUTH_CLIENT_ID": "${{ secrets.TS_OAUTH_CLIENT_ID }}",
                "TS_OAUTH_SECRET": "${{ secrets.TS_OAUTH_SECRET }}",
            },
        )
        self.assertNotIn("tailscale/github-action", self.text)

    def test_product_credentials_are_fixed_and_scrubbed(self) -> None:
        commands = self.step("Run fixed Maven publication profile")
        self.assertEqual(
            {
                key: commands["env"][key]
                for key in ("CI_MAVEN_PUBLISH_USERNAME", "CI_MAVEN_PUBLISH_TOKEN", "CI_MAVEN_READ_TOKEN")
            },
            {
                "CI_MAVEN_PUBLISH_USERNAME": "${{ secrets.MAVEN_PUBLISH_USERNAME }}",
                "CI_MAVEN_PUBLISH_TOKEN": "${{ secrets.MAVEN_PUBLISH_TOKEN }}",
                "CI_MAVEN_READ_TOKEN": "${{ secrets.MAVEN_READ_TOKEN }}",
            },
        )
        scrub = self.step("Scrub configured CI secrets from private log")
        for name in (
            "CI_SECRET_MAVEN_PUBLISH_USERNAME",
            "CI_SECRET_MAVEN_PUBLISH_TOKEN",
            "CI_SECRET_MAVEN_READ_TOKEN",
            "CI_SECRET_TAILSCALE_OAUTH_CLIENT_ID",
            "CI_SECRET_TAILSCALE_OAUTH_SECRET",
        ):
            self.assertIn(name, scrub["env"])

    def test_evidence_convention_is_fixed_optional_and_immutable(self) -> None:
        evidence = self.step("Validate optional immutable publication evidence")
        run = evidence["run"]
        self.assertEqual(evidence["env"]["EVIDENCE_DIR"], "${{ runner.temp }}/maven-publication-evidence")
        self.assertEqual(evidence["env"]["RESULT_FILE"], "${{ runner.temp }}/maven-publication-result.json")
        for value in (
            "publication.zip",
            "manifest.json",
            '{"schema_version", "publication_id"}',
            "[A-Za-z0-9][A-Za-z0-9._+-]{0,127}",
            "Maven publication manifest must be a JSON object",
        ):
            self.assertIn(value, run)

        archive = self.step("Store immutable Maven publication archive")
        manifest = self.step("Store immutable Maven publication manifest")
        for step, file_name in ((archive, "publication.zip"), (manifest, "manifest.json")):
            self.assertEqual(step["uses"], "StreamScapeTV/ci-workflows/actions/s3-upload@main")
            self.assertEqual(step["if"], "${{ steps.evidence.outputs.produced == 'true' }}")
            self.assertEqual(step["with"]["repository"], "${{ inputs.repository || github.repository }}")
            self.assertEqual(step["with"]["kind"], "releases")
            self.assertEqual(step["with"]["id"], "${{ steps.evidence.outputs.publication_id }}")
            self.assertEqual(step["with"]["file_name"], file_name)
            self.assertTrue(step["with"]["immutable"])
        self.assertNotIn("latest", str(archive).lower())
        self.assertNotIn("latest", str(manifest).lower())

    def test_evidence_result_parser_executes_fail_closed(self) -> None:
        run = self.step("Validate optional immutable publication evidence")["run"]
        lines = run.splitlines()
        start = next(i for i, line in enumerate(lines) if 'python3 - "${RESULT_FILE}" "${manifest}"' in line)
        end = next(i for i, line in enumerate(lines[start + 1 :], start + 1) if line == "PY")
        script = "\n".join(lines[start + 1 : end]) + "\n"

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            result = root / "result.json"
            manifest = root / "manifest.json"
            manifest.write_text("{}\n", encoding="utf-8")

            result.write_text(
                json.dumps({"schema_version": 1, "publication_id": "1.2.3-test.abc"}) + "\n",
                encoding="utf-8",
            )
            valid = subprocess.run(
                [sys.executable, "-", str(result), str(manifest)],
                input=script,
                text=True,
                capture_output=True,
            )
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(valid.stdout.strip(), "1.2.3-test.abc")

            for invalid in (
                {"schema_version": 1, "publication_id": "../escape"},
                {"schema_version": 2, "publication_id": "1.2.3"},
                {"schema_version": 1, "publication_id": "1.2.3", "extra": True},
            ):
                result.write_text(json.dumps(invalid) + "\n", encoding="utf-8")
                completed = subprocess.run(
                    [sys.executable, "-", str(result), str(manifest)],
                    input=script,
                    text=True,
                    capture_output=True,
                )
                self.assertNotEqual(completed.returncode, 0)

            result.write_text(
                json.dumps({"schema_version": 1, "publication_id": "1.2.3"}) + "\n",
                encoding="utf-8",
            )
            manifest.write_text("[]\n", encoding="utf-8")
            non_object = subprocess.run(
                [sys.executable, "-", str(result), str(manifest)],
                input=script,
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(non_object.returncode, 0)

if __name__ == "__main__":
    unittest.main()
