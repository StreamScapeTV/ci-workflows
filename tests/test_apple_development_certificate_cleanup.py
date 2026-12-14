from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/ci"))
import apple_development_certificate_cleanup as cleanup


def listing(identifier="ABC123", kind="DEVELOPMENT", name="Created via API", count=1):
    item = {"id": identifier, "attributes": {"certificateType": kind, "name": name, "displayName": name}}
    return 200, json.dumps({"data": [item] * count}).encode()


class DevelopmentCertificateCleanupTests(unittest.TestCase):
    def test_only_a_throwaway_development_certificate_is_selected(self) -> None:
        ask = lambda kind, **kw: (lambda method, url, jwt: listing(kind=kind, **kw))
        self.assertEqual(cleanup.throwaway_certificate_id("j", "AA", ask("DEVELOPMENT")), "ABC123")
        self.assertEqual(cleanup.throwaway_certificate_id("j", "AA", ask("IOS_DEVELOPMENT")), "ABC123")
        for refused in (ask("DISTRIBUTION"), ask("IOS_DISTRIBUTION"), ask("DEVELOPMENT", name="Muhammad Imran Faruqi"),
                        ask("DEVELOPMENT", count=2), ask("DEVELOPMENT", identifier="../x")):
            self.assertIsNone(cleanup.throwaway_certificate_id("j", "AA", refused))
        self.assertIsNone(cleanup.throwaway_certificate_id("j", "AA", lambda m, u, j: (403, b"")))
        self.assertIsNone(cleanup.throwaway_certificate_id("j", "AA", lambda m, u, j: (200, b"not json")))

    def test_local_serials_use_the_api_form_without_leading_zeros(self) -> None:
        pem = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        calls = iter([type("R", (), {"stdout": pem.encode()})(), type("R", (), {"stdout": b"serial=0ABC12\n"})()])
        with patch.object(cleanup.subprocess, "run", side_effect=lambda *a, **k: next(calls)):
            self.assertEqual(cleanup.local_serials([]), ["ABC12"])

    def _root(self, with_key=True):
        root = Path(tempfile.mkdtemp())
        if with_key:
            (root / "central-apple-testflight").mkdir()
            (root / "central-apple-testflight" / "AuthKey.p8").write_text("key")
        return root

    def test_revokes_only_serials_of_this_runner_that_are_throwaways(self) -> None:
        root = self._root()
        calls = []

        def request(method, url, jwt):
            calls.append((method, url))
            if method == "GET":
                return listing(identifier="OURS") if "AA" in url else listing(kind="DISTRIBUTION", identifier="DIST")
            return 204, b""

        env = {"CI_APPLE_TESTFLIGHT_KEY_ID": "K" * 10, "CI_APPLE_TESTFLIGHT_ISSUER_ID": "x", "RUNNER_ENVIRONMENT": "github-hosted"}
        with patch.dict(os.environ, env):
            result = cleanup.run(root, serials=lambda search: ["AA", "BB"], request=request, make_jwt=lambda *a: "jwt")
        self.assertEqual(result, (1, 0))
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [("DELETE", cleanup.API_URL + "/OURS")])
        self.assertEqual(list(root.glob("central-apple-devcert-*")), [], "the private key copy is removed")

    def test_a_failed_revoke_is_counted_not_raised(self) -> None:
        root = self._root()
        request = lambda m, u, j: listing() if m == "GET" else (500, b"")
        env = {"CI_APPLE_TESTFLIGHT_KEY_ID": "K" * 10, "CI_APPLE_TESTFLIGHT_ISSUER_ID": "x", "RUNNER_ENVIRONMENT": "github-hosted"}
        with patch.dict(os.environ, env):
            self.assertEqual(cleanup.run(root, serials=lambda search: ["AA"], request=request, make_jwt=lambda *a: "j"), (0, 1))

    def test_nothing_happens_without_key_credentials_or_local_certificates(self) -> None:
        def boom(*a, **k):
            raise AssertionError("must not be called")
        env = {"CI_APPLE_TESTFLIGHT_KEY_ID": "K" * 10, "CI_APPLE_TESTFLIGHT_ISSUER_ID": "x", "RUNNER_ENVIRONMENT": "github-hosted"}
        with patch.dict(os.environ, env):
            self.assertEqual(cleanup.run(self._root(False), serials=boom, request=boom, make_jwt=boom), (0, 0))
            self.assertEqual(cleanup.run(self._root(), serials=lambda search: [], request=boom, make_jwt=boom), (0, 0))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cleanup.run(self._root(), serials=boom, request=boom, make_jwt=boom), (0, 0))

    def test_only_macos_is_admitted_and_failures_never_fail_the_release(self) -> None:
        out = io.StringIO()
        with patch.dict(os.environ, {"RUNNER_OS": "Linux", "RUNNER_ENVIRONMENT": "self-hosted"}), redirect_stdout(out):
            self.assertEqual(cleanup.main(), 0)
        self.assertIn("SKIPPED", out.getvalue())
        out = io.StringIO()
        env = {"RUNNER_OS": "macOS", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_TEMP": tempfile.mkdtemp()}
        with patch.dict(os.environ, env), patch.object(cleanup, "run", side_effect=RuntimeError("secret-ish")), \
                redirect_stdout(out):
            self.assertEqual(cleanup.main(), 0)
        self.assertEqual(out.getvalue().strip(), "APPLE_DEV_CERT_CLEANUP=WARNING")

    def test_a_self_hosted_mac_reads_only_the_runs_temporary_keychain(self) -> None:
        root = self._root()
        with patch.dict(os.environ, {"RUNNER_ENVIRONMENT": "self-hosted"}):
            self.assertIsNone(cleanup.keychains(root), "without the temporary keychain nothing is read")
            keychain = root / "central-apple-distribution-signing-v1" / "distribution.keychain-db"
            keychain.parent.mkdir()
            keychain.write_text("")
            self.assertEqual(cleanup.keychains(root), [str(keychain)])
        with patch.dict(os.environ, {"RUNNER_ENVIRONMENT": "github-hosted"}):
            self.assertEqual(cleanup.keychains(root), [])

    def test_workflow_step_runs_always_after_the_lane_and_before_the_key_is_deleted(self) -> None:
        workflow = yaml.safe_load((ROOT / ".github/workflows/apple.yml").read_text())
        steps = next(job for job in workflow["jobs"].values()
                     if any(s.get("name") == "Run fixed Apple lane" for s in job.get("steps", [])))["steps"]
        names = [s.get("name") for s in steps]
        step = steps[names.index("Revoke this run's throwaway Apple development certificates")]
        self.assertIn("always()", step["if"])
        self.assertIn("testflight", step["if"])
        self.assertEqual(set(step["env"]), {"CI_APPLE_TESTFLIGHT_KEY_ID", "CI_APPLE_TESTFLIGHT_ISSUER_ID"})
        self.assertNotIn("continue-on-error", step)
        self.assertEqual(step["timeout-minutes"], 5)
        self.assertLess(names.index("Run fixed Apple lane"), names.index(step["name"]))
        self.assertLess(names.index(step["name"]), names.index("Clean TestFlight credential and release state"))


if __name__ == "__main__":
    unittest.main()
