from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
import urllib.error

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "vault-sync.yml"
SCRIPT = ROOT / "scripts" / "ci" / "vault_sync.py"
spec = importlib.util.spec_from_file_location("vault_sync", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

# The release names of NS-45.4 / NS-50.9 that are secrets of this repository (owner, 22 Dec 2026). Nothing else.
RELEASE_NAMES = [
    "APPLE_TEAM_ID",
    "APP_STORE_CONNECT_KEY_ID",
    "APP_STORE_CONNECT_ISSUER_ID",
    "APP_STORE_CONNECT_API_KEY_P8_BASE64",
    "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64",
]
# The vault name of each copy step and the repository secret it reads (the registry names come from FORGEJO_REGISTRY_*).
SOURCES = {**{n: n for n in RELEASE_NAMES}, "REGISTRY_USERNAME": "FORGEJO_REGISTRY_USERNAME", "REGISTRY_WRITE_TOKEN": "FORGEJO_REGISTRY_TOKEN"}
BACKUP_NAMES = ["BACKUP_S3_ENDPOINT", "BACKUP_S3_BUCKET", "BACKUP_S3_REGION", "BACKUP_S3_ACCESS_KEY_ID", "BACKUP_S3_SECRET_ACCESS_KEY"]
SOURCES.update({n: n for n in BACKUP_NAMES})
# The FINANCE_ Android upload key (owner, 24 Dec 2026).
FINANCE_KEY_NAMES = [f"FINANCE_ANDROID_PLAY_UPLOAD_{n}" for n in ("KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD")]
SOURCES.update({n: n for n in FINANCE_KEY_NAMES})
ALLOWED = [*RELEASE_NAMES, "REGISTRY_USERNAME", "REGISTRY_WRITE_TOKEN", *BACKUP_NAMES, *FINANCE_KEY_NAMES]
# The RevenueCat public SDK keys (owner, 24 Dec 2026), under the same names here and in the vault.
REVENUECAT_NAMES = ["REVENUECAT_IOS_KEY", "REVENUECAT_ANDROID_KEY", "FINANCE_REVENUECAT_IOS_KEY", "FINANCE_REVENUECAT_ANDROID_KEY",
                    "INFRANIVO_INFRA_REVENUECAT_IOS_KEY", "INFRANIVO_INFRA_REVENUECAT_ANDROID_KEY"]
SOURCES.update({n: n for n in REVENUECAT_NAMES})
ALLOWED += REVENUECAT_NAMES
# The Directus license key of the tests (owner, 24 Dec 2026).
SOURCES["DIRECTUS_LICENSE_KEY"] = "DIRECTUS_LICENSE_KEY"
ALLOWED.append("DIRECTUS_LICENSE_KEY")
# Sentry's organization token (owner, 31 Dec 2026, CW#1349); a new one replaces the old one.
SOURCES["SENTRY_AUTH_TOKEN"] = "SENTRY_AUTH_TOKEN"
ALLOWED.append("SENTRY_AUTH_TOKEN")
# The S3 transport names of the screenshots (owner, 25 Dec 2026, ASS#887); their steps never replace a set value.
TRANSPORT_NAMES = ["S3_ENDPOINT", "S3_BUCKET", "S3_GITHUB_TRANSPORT_ACCESS_KEY", "S3_GITHUB_TRANSPORT_SECRET_KEY"]
SOURCES.update({n: n for n in TRANSPORT_NAMES})
ALLOWED += TRANSPORT_NAMES
# The general and DIRECTUS_ upload keys and the DIRECTUS_ Firebase file (owner, 26 Dec 2026, CW#1327); never replaced once set.
UPLOAD_NAMES = [f"{p}ANDROID_PLAY_UPLOAD_{n}" for p in ("", "DIRECTUS_")
                for n in ("KEYSTORE_BASE64", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD")]
UPLOAD_NAMES.append("DIRECTUS_ANDROID_GOOGLE_SERVICES_JSON_BASE64")
SOURCES.update({n: n for n in UPLOAD_NAMES})
ALLOWED += UPLOAD_NAMES
SECRET_REF = re.compile(r"secrets(?:\.([A-Za-z0-9_]+)|\[)")


def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


class Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


class VaultSyncWorkflowTests(unittest.TestCase):
    def test_dispatch_only_with_a_names_input(self):
        document = workflow()
        on = document.get("on") or document[True]
        self.assertEqual(list(on), ["workflow_dispatch"])
        self.assertEqual(list(on["workflow_dispatch"]["inputs"]), ["names"])
        self.assertEqual(document["permissions"], {"contents": "read"})
        self.assertIn("refs/heads/main", document["jobs"]["sync"]["if"])

    def test_allow_list_is_exactly_the_release_names(self):
        allowed = workflow()["env"]["VAULT_SYNC_ALLOWED"].split(",")
        self.assertEqual(allowed, ALLOWED)

    def test_one_step_per_allowed_name_and_no_other_secret(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("toJSON(secrets", text)
        self.assertNotIn("secrets[", text)
        self.assertNotIn("secrets: inherit", text)
        referenced = set(SECRET_REF.findall(text))
        self.assertEqual(referenced, {*SOURCES.values(), "AGENT_STATE_KEY", "TS_OAUTH_CLIENT_ID", "TS_OAUTH_SECRET"})
        steps = workflow()["jobs"]["sync"]["steps"]
        copies = [s for s in steps if s.get("name", "").startswith("Copy ")]
        self.assertEqual([s["name"] for s in copies], [f"Copy {n}" for n in ALLOWED])
        for name, step in zip(ALLOWED, copies):
            self.assertEqual(step["env"]["VAULT_VALUE"], "${{ secrets.%s }}" % SOURCES[name])
            self.assertEqual(step["if"], "${{ contains(steps.names.outputs.names, ',%s,') }}" % name)
            self.assertEqual(step["run"], f"python3 central-ci/scripts/ci/vault_sync.py set {name}")
            self.assertEqual(step["env"].get("VAULT_KEEP_EXISTING"), "1" if name in TRANSPORT_NAMES + UPLOAD_NAMES else None)
            self.assertEqual(sorted(SECRET_REF.findall(yaml.safe_dump(step))), sorted([SOURCES[name], "AGENT_STATE_KEY"]))
        # Only the copy steps see a release secret or the client key; the check step sees neither.
        for step in steps:
            dumped = yaml.safe_dump(step)
            if step not in copies:
                self.assertNotIn("VAULT_VALUE", dumped)
                self.assertNotIn("AGENT_STATE_KEY", dumped)

    def test_no_value_is_echoed_or_interpolated_into_shell(self):
        for step in workflow()["jobs"]["sync"]["steps"]:
            run = step.get("run", "")
            self.assertNotIn("${{", run, step.get("name"))
            self.assertNotIn("echo", run, step.get("name"))
            self.assertNotIn("VAULT_VALUE", run, step.get("name"))

    def test_the_check_step_runs_before_the_network_and_any_secret(self):
        names = [s.get("name") for s in workflow()["jobs"]["sync"]["steps"]]
        self.assertLess(names.index("Check the requested names against the allow-list"), names.index("Connect private network"))
        self.assertLess(names.index("Connect private network"), names.index(f"Copy {RELEASE_NAMES[0]}"))

    def test_inventory_lists_the_workflow_and_script(self):
        inventory = (ROOT / "INVENTORY.yaml").read_text(encoding="utf-8")
        self.assertIn("vault_sync: .github/workflows/vault-sync.yml", inventory)
        self.assertIn("vault_sync: scripts/ci/vault_sync.py", inventory)


class VaultSyncScriptTests(unittest.TestCase):
    allowed = ",".join(RELEASE_NAMES)

    def test_names_are_trimmed_and_deduplicated(self):
        self.assertEqual(mod.parse_names(" APPLE_TEAM_ID, APPLE_TEAM_ID ,APP_STORE_CONNECT_KEY_ID,", self.allowed),
                         ["APPLE_TEAM_ID", "APP_STORE_CONNECT_KEY_ID"])

    def test_a_name_outside_the_allow_list_refuses_the_run(self):
        for raw in ("AGENT_STATE_KEY", "APPLE_TEAM_ID,TS_OAUTH_SECRET", "apple_team_id", "", " , "):
            with self.assertRaises(ValueError, msg=raw):
                mod.parse_names(raw, self.allowed)

    def test_check_writes_a_delimited_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            code = mod.check({"VAULT_SYNC_NAMES": "APPLE_TEAM_ID", "VAULT_SYNC_ALLOWED": self.allowed, "GITHUB_OUTPUT": str(output)})
            self.assertEqual(code, 0)
            self.assertEqual(output.read_text(), "names=,APPLE_TEAM_ID,\n")
            self.assertEqual(mod.check({"VAULT_SYNC_NAMES": "CF_ACCESS_CLIENT_SECRET", "VAULT_SYNC_ALLOWED": self.allowed,
                                        "GITHUB_OUTPUT": str(output)}), 1)
            self.assertEqual(output.read_text(), "names=,APPLE_TEAM_ID,\n")

    def test_value_and_key_are_masked_first_and_never_printed(self):
        value = '{"type": "service_account",\n"private_key": "50%-secret"}'
        calls = []

        def opener(request, timeout):
            calls.append(json.loads(request.data))
            return Response(b'{"result": "created"}')

        out = io.StringIO()
        code = mod.set_secret("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64",
                              {"VAULT_VALUE": value, "AGENT_STATE_KEY": "client-key-123", "AGENT_STATE_URL": "http://as/rest/v1"},
                              opener, out)
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        masks = [l for l in lines if l.startswith("::add-mask::")]
        self.assertEqual(lines[: len(masks)], masks, "masks come before any other line")
        for piece in ('{"type": "service_account",', '"private_key": "50%25-secret"}', "client-key-123"):
            self.assertIn("::add-mask::" + piece, masks)
        self.assertIn("::add-mask::" + json.dumps(value)[1:-1].replace("%", "%25"), masks)
        rest = "\n".join(lines[len(masks):])
        self.assertNotIn("secret", rest.replace("vault-sync", ""))
        self.assertEqual(rest, "vault-sync: GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64 created")
        self.assertEqual(calls, [{"p_name": "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", "p_value": value, "p_actor": "owner",
                                  "p_description": "copied from GitHub vault-sync"}])

    def test_a_missing_secret_is_refused_without_a_call(self):
        def opener(request, timeout):
            raise AssertionError("no call")

        self.assertEqual(mod.set_secret("APPLE_TEAM_ID", {"AGENT_STATE_KEY": "k", "AGENT_STATE_URL": "http://as"}, opener, io.StringIO()), 1)

    def test_a_refusal_reports_only_code_and_message(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {},
                                         io.BytesIO(b'{"code": "P0001", "message": "not_allowed", "details": "x"}'))

        err = io.StringIO()
        stdout = sys.stderr
        sys.stderr = err
        try:
            code = mod.set_secret("APPLE_TEAM_ID", {"VAULT_VALUE": "TEAM123", "AGENT_STATE_KEY": "k", "AGENT_STATE_URL": "http://as"},
                                  opener, io.StringIO())
        finally:
            sys.stderr = stdout
        self.assertEqual(code, 1)
        self.assertIn("HTTP 403 P0001 not_allowed", err.getvalue())
        self.assertNotIn("TEAM123", err.getvalue())

    def keep(self, listing: bytes | Exception, env: dict | None = None) -> tuple[int, list[str], str]:
        calls, err = [], io.StringIO()

        def opener(request, timeout):
            calls.append(request.full_url.rsplit("/", 1)[1])
            if calls[-1] == "set_vault_secret":
                return Response(b'{"result": "created"}')
            self.assertEqual(json.loads(request.data), {"p_actor": "owner"})
            if isinstance(listing, Exception):
                raise listing
            return Response(listing)

        base = {"VAULT_VALUE": "new-value", "AGENT_STATE_KEY": "k", "AGENT_STATE_URL": "http://as", "VAULT_KEEP_EXISTING": "1"}
        with contextlib.redirect_stderr(err):
            code = mod.set_secret("S3_BUCKET", {**base, **(env or {})}, opener, io.StringIO())
        self.assertNotIn("new-value", err.getvalue())
        return code, calls, err.getvalue()

    def test_a_set_name_is_kept_and_nothing_written(self):
        code, calls, err = self.keep(b'[{"name": "S3_BUCKET", "set": true}]')
        self.assertEqual((code, calls), (1, ["list_vault_secret_names"]))
        self.assertIn("S3_BUCKET is already set in the vault", err)

    def test_an_unset_name_is_written(self):
        for listing in (b"[]", b'[{"name": "S3_BUCKET", "set": false}, {"name": "S3_ENDPOINT", "set": true}]'):
            code, calls, _ = self.keep(listing)
            self.assertEqual((code, calls), (0, ["list_vault_secret_names", "set_vault_secret"]), listing)

    def test_an_unreadable_list_refuses(self):
        for listing in (b"", b"<html>", b'{"name": "S3_BUCKET"}', b'[{"name": "S3_BUCKET"}]', b'["S3_BUCKET"]',
                        urllib.error.URLError("down")):
            code, calls, err = self.keep(listing)
            self.assertEqual((code, calls), (1, ["list_vault_secret_names"]), listing)
            self.assertIn("list_vault_secret_names", err)

    def test_other_names_are_written_without_asking(self):
        code, calls, _ = self.keep(b"[]", {"VAULT_KEEP_EXISTING": ""})
        self.assertEqual((code, calls), (0, ["set_vault_secret"]))


if __name__ == "__main__":
    unittest.main()
