from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from scripts.ci import swiftpm_binary

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/apple-swiftpm.yml"
DISPATCH = ROOT / ".github/workflows/central-ci-dispatch.yml"
HELPER = ROOT / "scripts/ci/swiftpm_binary.py"


class AppleSwiftPMWorkflowTests(unittest.TestCase):
    def test_gitea_is_registry_only_and_never_a_git_mutation_target(self) -> None:
        workflow_text = WORKFLOW.read_text(encoding="utf-8")
        helper_text = HELPER.read_text(encoding="utf-8")
        combined = workflow_text + "\n" + helper_text
        self.assertIn('REGISTRY_HOST = "git.faruqi.dev"', helper_text)
        self.assertIn('REGISTRY_PREFIX = ("api", "packages", "mimranfaruqi", "generic")', helper_text)
        self.assertIn('connection.putrequest("PUT", parsed.path)', helper_text)
        for forbidden in (
            "git push",
            'self.run(["git", "tag"',
            'self.run(["git", "commit"',
            "ci@git.faruqi.dev",
            "gitea-askpass",
        ):
            self.assertNotIn(forbidden, combined)
        self.assertNotRegex(combined, r"git\.faruqi\.dev/[^\s\"\']+\.git")
        self.assertNotIn("PublicationRepository", combined)
        self.assertNotIn("PackageRepository", combined)

    def test_central_owns_artifact_transport_and_product_wrapper_gets_no_registry_secret(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        prepare = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["publish"]["steps"]
        prepare_step = next(step for step in prepare if step.get("name") == "Prepare exact-source binary artifacts")
        env = prepare_step["env"]
        self.assertNotIn("PACKAGE_PUBLISH_TOKEN", env)
        self.assertNotIn("PACKAGE_READ_TOKEN", env)
        self.assertNotIn("CI_SWIFTPM_BINARY_PACKAGE_TOKEN", env)
        self.assertIn("CI_SWIFTPM_BINARY_EVIDENCE_DIR", env)
        self.assertIn("CI_SWIFTPM_BINARY_RESULT_FILE", env)
        self.assertIn("swiftpm_binary.py publish", text)
        self.assertIn("Publish and read back immutable binary cohort", text)

    def _private_controls_script(self) -> str:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        return next(
            step["run"]
            for step in workflow["jobs"]["publish"]["steps"]
            if step.get("name") == "Validate private GitHub and artifact read policy"
        )

    def _publish_step(self, name: str) -> dict:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        return next(step for step in workflow["jobs"]["publish"]["steps"] if step.get("name") == name)

    def _resolve_read_policy(self, repository: str) -> str:
        step = self._publish_step("Resolve private package read policy")
        self.assertEqual(step["env"], {"SOURCE_REPOSITORY": "${{ inputs.repository }}"})
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "central-ci").symlink_to(ROOT, target_is_directory=True)
            step_log = root / "step-log.sh"
            step_log.write_text("", encoding="utf-8")
            output = root / "github-output.txt"
            subprocess.run(
                ["bash", "-c", step["run"]],
                cwd=root,
                env={
                    **os.environ,
                    "SOURCE_REPOSITORY": repository,
                    "CI_STEP_LOG_SH": str(step_log),
                    "GITHUB_OUTPUT": str(output),
                    "CI_LOG": str(root / "ci.log"),
                },
                check=True,
            )
            return output.read_text(encoding="utf-8")

    def test_read_policy_step_emits_the_central_allow_list_decision(self) -> None:
        self.assertEqual(self._resolve_read_policy("StreamScapeTV/example-swift"), "mode=authenticated\n")
        for name in swiftpm_binary.CREDENTIAL_FREE_READ_REPOSITORIES:
            self.assertEqual(self._resolve_read_policy(f"StreamScapeTV/{name}"), "mode=credential-free\n")

    def test_publication_readback_stays_authenticated_and_consumers_follow_the_policy(self) -> None:
        env = self._publish_step("Publish and read back immutable binary cohort")["env"]
        self.assertEqual(env["CI_SWIFTPM_BINARY_READ_POLICY"], "authenticated")
        self.assertEqual(env["CI_SWIFTPM_BINARY_PACKAGE_READ_TOKEN"], "${{ secrets.PACKAGE_READ_TOKEN }}")
        self.assertNotIn("if", self._publish_step("Validate authenticated package read credential"))
        for name in ("Validate private GitHub and artifact read policy", "Run two fresh ordinary SwiftPM/Xcode consumers"):
            env = self._publish_step(name)["env"]
            self.assertEqual(env["REGISTRY_READ_POLICY"], "${{ steps.read_policy.outputs.mode }}")
            for key in ("CI_PACKAGE_USERNAME", "CI_PACKAGE_READ_TOKEN"):
                self.assertIn("steps.read_policy.outputs.mode == 'authenticated' &&", env[key])

    def _run_private_controls(
        self, anonymous_mode: str, read_policy: str = "authenticated"
    ) -> tuple[subprocess.CompletedProcess[str], str, str, str]:
        artifact = b"private-swift-binary-artifact"
        checksum = hashlib.sha256(artifact).hexdigest()
        artifact_b64 = base64.b64encode(artifact).decode("ascii")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            curl_trace = root / "curl-trace.txt"
            git_trace = root / "git-trace.txt"

            curl_script = fake_bin / "curl"
            curl_script.write_text(
                "#!/usr/bin/env python3\n"
                "import base64\n"
                "import os\n"
                "from pathlib import Path\n"
                "import sys\n"
                "args = sys.argv[1:]\n"
                "if not args or args[0] != '--disable':\n"
                "    raise SystemExit(99)\n"
                f"trace = Path({str(curl_trace)!r})\n"
                "with trace.open('a', encoding='utf-8') as handle:\n"
                "    handle.write('HOME=' + os.environ.get('HOME', '') + '\\n')\n"
                "    handle.write('CURL_HOME=' + os.environ.get('CURL_HOME', '') + '\\n')\n"
                "    handle.write('XDG_CONFIG_HOME=' + os.environ.get('XDG_CONFIG_HOME', '') + '\\n')\n"
                "    handle.write('AMBIENT_HEADER=' + os.environ.get('AMBIENT_HEADER', '<unset>') + '\\n')\n"
                "    handle.write('AUTHENTICATED=' + str('--netrc-file' in args).lower() + '\\n')\n"
                "out = Path(args[args.index('--output') + 1])\n"
                "if '--dump-header' in args:\n"
                "    Path(args[args.index('--dump-header') + 1]).write_text('HTTP/1.1 401 Unauthorized\\n', encoding='utf-8')\n"
                "authenticated = '--netrc-file' in args\n"
                f"artifact = base64.b64decode({artifact_b64!r})\n"
                "if authenticated:\n"
                "    out.write_bytes(artifact)\n"
                "    sys.stdout.write('200')\n"
                "    raise SystemExit(0)\n"
                f"mode = {anonymous_mode!r}\n"
                "if mode == 'deny':\n"
                "    out.write_bytes(b'authentication required')\n"
                "    sys.stdout.write('401')\n"
                "    raise SystemExit(0)\n"
                "if mode == 'exact-public':\n"
                "    out.write_bytes(artifact)\n"
                "    sys.stdout.write('200')\n"
                "    raise SystemExit(0)\n"
                "if mode == 'unexpected-2xx':\n"
                "    out.write_bytes(b'login page')\n"
                "    sys.stdout.write('200')\n"
                "    raise SystemExit(0)\n"
                "if mode == 'missing':\n"
                "    out.write_bytes(b'not found')\n"
                "    sys.stdout.write('404')\n"
                "    raise SystemExit(0)\n"
                "if mode == 'redirect':\n"
                "    out.write_bytes(b'')\n"
                "    sys.stdout.write('302')\n"
                "    raise SystemExit(0)\n"
                "if mode == 'transport':\n"
                "    sys.stdout.write('000')\n"
                "    raise SystemExit(7)\n"
                "raise SystemExit(98)\n",
                encoding="utf-8",
            )
            curl_script.chmod(0o755)

            git_script = fake_bin / "git"
            git_script.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "from pathlib import Path\n"
                "import sys\n"
                f"Path({str(git_trace)!r}).write_text(\n"
                "    'HOME=' + os.environ.get('HOME', '') + '\\n'\n"
                "    + 'GIT_CONFIG_COUNT=' + os.environ.get('GIT_CONFIG_COUNT', '<unset>') + '\\n'\n"
                "    + 'AMBIENT_GIT_AUTH=' + os.environ.get('AMBIENT_GIT_AUTH', '<unset>') + '\\n',\n"
                "    encoding='utf-8',\n"
                ")\n"
                "print(\"fatal: could not read Username for 'https://github.com': terminal prompts disabled\", file=sys.stderr)\n"
                "raise SystemExit(128)\n",
                encoding="utf-8",
            )
            git_script.chmod(0o755)

            sha256sum_script = fake_bin / "sha256sum"
            sha256sum_script.write_text(
                "#!/bin/sh\n"
                "echo 'sha256sum must not be required by the macOS-portable control' >&2\n"
                "exit 97\n",
                encoding="utf-8",
            )
            sha256sum_script.chmod(0o755)

            receipt = root / "receipt.json"
            url = "https://git.faruqi.dev/api/packages/fixture-user/generic/swift-binary/1.2.3/fixture.zip"
            receipt.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "packageURL": "https://github.com/example-org/private-swift-package.git",
                        "version": "1.2.3",
                        "packageRevision": "a" * 40,
                        "artifactCount": 1,
                        "replayed": True,
                        "artifacts": [
                            {
                                "target": "FixtureXCFramework",
                                "url": url,
                                "checksum": checksum,
                                "size": len(artifact),
                            }
                        ],
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            ci_log = root / "ci.log"
            ci_log.write_text("", encoding="utf-8")
            ambient_home = root / "ambient-home"
            ambient_home.mkdir()
            (ambient_home / ".curlrc").write_text(
                'header = "Authorization: Basic ambient"\n', encoding="utf-8"
            )
            result = subprocess.run(
                ["bash", "-c", self._private_controls_script()],
                cwd=ROOT,
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:{os.environ['PATH']}",
                    "HOME": str(ambient_home),
                    "CURL_HOME": str(ambient_home),
                    "XDG_CONFIG_HOME": str(ambient_home),
                    "AMBIENT_HEADER": "Authorization: Basic ambient",
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                    "GIT_CONFIG_VALUE_0": "Authorization: Basic ambient",
                    "AMBIENT_GIT_AUTH": "present",
                    "RUNNER_TEMP": str(root),
                    "CI_LOG": str(ci_log),
                    "PUBLICATION_RECEIPT": str(receipt),
                    "PACKAGE_URL": "https://github.com/example-org/private-swift-package.git",
                    "VERSION": "1.2.3",
                    "REGISTRY_READ_POLICY": read_policy,
                    "CI_PACKAGE_USERNAME": "fixture-user" if read_policy == "authenticated" else "",
                    "CI_PACKAGE_READ_TOKEN": "fixture-read-token" if read_policy == "authenticated" else "",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            return (
                result,
                ci_log.read_text(encoding="utf-8", errors="replace"),
                curl_trace.read_text(encoding="utf-8", errors="replace") if curl_trace.exists() else "",
                git_trace.read_text(encoding="utf-8", errors="replace") if git_trace.exists() else "",
            )

    def test_private_controls_cover_github_git_and_generic_artifact_reads(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        controls = self._private_controls_script()
        self.assertIn("Validate private GitHub and artifact read policy", text)
        self.assertIn("PUBLICATION_RECEIPT", text)
        self.assertIn("publication_receipt=", controls)
        self.assertIn("env -i", controls)
        self.assertIn("curl --disable --silent --show-error", controls)
        self.assertNotIn("|| true", controls)
        self.assertIn("classification=authentication_refusal", controls)
        self.assertIn("classification=transport_error", controls)
        self.assertIn("classification=unexpected_2xx", controls)
        self.assertIn("artifact_authenticated_readback classification=exact", controls)
        self.assertIn("artifact_credential_free_readback classification=exact", controls)
        self.assertIn("REGISTRY_READ_POLICY", controls)
        self.assertIn("hashlib.sha256()", controls)
        self.assertIn("sha256_file", controls)
        self.assertNotIn("sha256sum", controls)
        self.assertIn("git -c credential.helper= -c core.askPass=/usr/bin/false", controls)
        self.assertIn("Private GitHub Swift package is readable without authentication", controls)
        self.assertIn("Strict Swift binary read policy unexpectedly allowed credential-free artifact access", controls)
        self.assertIn("machine github.com", text)
        self.assertIn("machine git.faruqi.dev", text)
        self.assertIn("x-access-token", text)
        self.assertIn('"${RUNNER_TEMP}/swiftpm-private-controls"', text)

    def test_private_controls_isolate_ambient_auth_and_verify_authenticated_exact_bytes(self) -> None:
        result, private_log, curl_trace, git_trace = self._run_private_controls("deny")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("publication_receipt=", private_log)
        self.assertIn("artifact_anonymous_control classification=authentication_refusal", private_log)
        self.assertIn("artifact_authenticated_readback classification=exact", private_log)
        self.assertIn("github_unauthenticated_control git_rc=128 classification=authentication_required", private_log)
        self.assertNotIn("AMBIENT_HEADER=Authorization", curl_trace)
        self.assertGreaterEqual(curl_trace.count("AMBIENT_HEADER=<unset>"), 2)
        self.assertIn("GIT_CONFIG_COUNT=<unset>", git_trace)
        self.assertIn("AMBIENT_GIT_AUTH=<unset>", git_trace)

    def test_private_controls_accept_approved_credential_free_exact_artifact_without_netrc(self) -> None:
        result, private_log, curl_trace, git_trace = self._run_private_controls(
            "exact-public", "credential-free"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("artifact_anonymous_control classification=exact_artifact_access", private_log)
        self.assertIn("artifact_credential_free_readback classification=exact", private_log)
        self.assertNotIn("AUTHENTICATED=true", curl_trace)
        self.assertIn("github_unauthenticated_control git_rc=128 classification=authentication_required", private_log)
        self.assertIn("GIT_CONFIG_COUNT=<unset>", git_trace)

    def test_private_controls_fail_closed_on_credential_free_auth_refusal(self) -> None:
        result, private_log, _, _ = self._run_private_controls("deny", "credential-free")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("artifact_anonymous_control classification=authentication_refusal", private_log)
        self.assertIn("did not return the exact artifact", result.stderr)

    def test_private_controls_fail_closed_on_transport_error(self) -> None:
        result, private_log, _, _ = self._run_private_controls("transport", "credential-free")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("artifact_anonymous_control classification=transport_error", private_log)
        self.assertIn("transport failure", result.stderr)

    def test_private_controls_reject_exact_anonymous_artifact_access(self) -> None:
        result, private_log, _, _ = self._run_private_controls("exact-public")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("artifact_anonymous_control classification=exact_artifact_access", private_log)
        self.assertIn("unexpectedly allowed credential-free artifact access", result.stderr)

    def test_private_controls_fail_closed_on_missing_or_redirected_credential_free_artifact(self) -> None:
        for mode in ("missing", "redirect"):
            with self.subTest(mode=mode):
                result, private_log, _, _ = self._run_private_controls(mode, "credential-free")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("classification=unexpected_http_status", private_log)
                self.assertIn("unexpected HTTP status", result.stderr)

    def test_private_controls_reject_nonartifact_http_2xx(self) -> None:
        result, private_log, _, _ = self._run_private_controls("unexpected-2xx", "credential-free")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("artifact_anonymous_control classification=unexpected_2xx", private_log)
        self.assertIn("without the exact artifact", result.stderr)


if __name__ == "__main__":
    unittest.main()
