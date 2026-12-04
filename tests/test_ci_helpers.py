# LEGACY_MIGRATION_RESIDUE: This file verifies still-live compatibility whose source currently contains concrete consumer identity; do not extend that identity coupling.
from pathlib import Path
import http.server
import json
import os
import subprocess
import tempfile
import threading
import urllib.parse
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[1]


class CiHelperTests(unittest.TestCase):
    def test_private_git_action_is_one_fixed_runner_aware_tailscale_boundary(self) -> None:
        path = ROOT / "actions/private-git/action.yml"
        action = yaml.safe_load(path.read_text())
        text = path.read_text()
        steps = {step["name"]: step for step in action["runs"]["steps"]}
        require = steps["Require fixed Central Tailscale credentials"]
        connect = steps["Connect to private Git service"]
        verify = steps["Verify private Git service reachability"]
        hosted = "${{ runner.environment == 'github-hosted' }}"
        self.assertEqual(require["if"], hosted)
        self.assertEqual(connect["if"], hosted)
        self.assertEqual(connect["uses"], "tailscale/github-action@v4")
        self.assertEqual(connect["with"]["tags"], "tag:github-ci")
        self.assertNotIn("if", verify)
        self.assertIn('("git.faruqi.dev", 443)', verify["run"])
        self.assertIn("TS_OAUTH_CLIENT_ID", require["run"] + str(connect["with"]))
        self.assertIn("TS_OAUTH_SECRET", require["run"] + str(connect["with"]))
        self.assertNotIn("sudo", text)
        self.assertNotIn("inputs:", text)
        android = (ROOT / ".github/workflows/android.yml").read_text()
        self.assertIn("actions/private-git@", android)
        self.assertNotIn("tailscale/github-action@v4", android)

    def test_agent_state_workflows_use_private_s3_logs_without_public_command_tee(self) -> None:
        plain_text_logs = {"android"}
        for name in ("apple", "android"):
            text = (ROOT / ".github/workflows" / f"{name}.yml").read_text()
            self.assertIn("S3_GITHUB_TRANSPORT_ACCESS_KEY", text)
            self.assertIn("actions/s3-upload@", text)
            self.assertNotIn("GOOGLE_DRIVE", text)
            # the text log lands at logs/<project>/<request_id>/<stage>/final.log, where agent-runner ci logs
            # --stage and its --follow reader find it (AS ci-workflows#1228)
            self.assertIn("stage: ${{ inputs.log_stage }}", text)
            self.assertNotIn("${{ github.run_id }}-${{ github.run_attempt }}.txt", text)
            if name in plain_text_logs:
                self.assertIn("file_name: final.log", text)
                self.assertIn("content_type: text/plain", text)
                self.assertNotIn("gzip: 'true'", text)
            elif name == "apple":
                # the seed object only; the final log is pushed to Loki (ci-workflows#1290)
                self.assertEqual(text.count("file_name: apple-checkpoint.log"), 1)
                self.assertNotIn("file_name: final.log", text)
                self.assertIn("actions/loki-log-stream@", text)
                self.assertNotIn("${{ github.run_id }}-${{ github.run_attempt }}-${{ matrix.lane }}.txt", text)
                self.assertIn("content_type: text/plain", text)
                self.assertNotIn("gzip: 'true'", text)
            else:
                self.assertIn("${{ github.run_id }}-${{ github.run_attempt }}.log.gz", text)
                self.assertIn("content_type: application/gzip", text)
                self.assertIn("gzip: 'true'", text)
            self.assertIn("inspect the private CI log", text)
            self.assertNotIn("R2_", text)
            self.assertNotIn("r2-upload", text)
            self.assertNotIn("tee -a", text)


    def test_fixed_profiles_replace_arbitrary_command_transport(self) -> None:
        forbidden = ("prepare_command", "build_command", "test_command", "release_command", "bash -lc")
        for name in ("apple", "android"):
            text = (ROOT / ".github/workflows" / f"{name}.yml").read_text()
            for value in forbidden:
                self.assertNotIn(value, text)
            self.assertIn("Scrub configured CI secrets from private log", text)
            self.assertIn("steps.scrub.outcome == 'success'", text)
        dispatch = (ROOT / ".github/workflows/central-ci-dispatch.yml").read_text()
        for value in forbidden[:-1]:
            self.assertNotIn(value, dispatch)

if __name__ == "__main__":
    unittest.main()
