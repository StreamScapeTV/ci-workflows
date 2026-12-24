"""scripts/ci/publish/testflight.sh uploads the one file in CI_OUT/dist, an ipa or a pkg (stub curl and tools)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/publish/testflight.sh"
STUBS = {
    "openssl": 'cat >/dev/null; printf x',
    "xxd": 'cat >/dev/null; printf x',
    "unzip": 'printf plist',
    "plutil": 'printf 1',
    "curl": 'case "$*" in *"apps?filter"*) echo \'{"data":[{"id":"1"}]}\' ;; *) echo \'{"data":[]}\' ;; esac',
    "xcrun": 'printf "%s " "$@"',
    "xcodebuild": 'printf "%s " "$@"',
}


class PublishTestflight(unittest.TestCase):
    def upload(self, name: str | None, github: bool = True) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            for tool, body in STUBS.items():
                path = root / "bin" / tool
                path.write_text(f"#!/usr/bin/env bash\n{body}\n")
                path.chmod(0o755)
            contents = root / "out/Runner.xcarchive/Products/Applications/Runner.app/Contents"
            contents.mkdir(parents=True)
            (contents / "Info.plist").write_text("plist")
            (root / "out/dist").mkdir()
            if name:
                (root / "out/dist" / name).write_text("file")
            (root / "ExportOptions.plist").write_text("plist")
            env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}", "CI_OUT": str(root / "out"),
                   "CI_EXPORT_OPTIONS": str(root / "ExportOptions.plist"),
                   "GITHUB_ACTIONS": "true" if github else ""}
            for variable, value in (("KEY_ID", "K"), ("ISSUER_ID", "I"), ("API_KEY_P8_BASE64", "eA==")):
                env[f"APP_STORE_CONNECT_{variable}"] = value
            return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)

    def test_one_file_of_either_kind_is_uploaded(self):
        for name in ("Runner.ipa", "Runner.pkg"):
            with self.subTest(name):
                result = self.upload(name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"/dist/{name} ", result.stdout)

    def test_on_a_machine_the_archive_is_uploaded_by_xcode_and_the_key_is_ignored(self):
        result = self.upload(None, github=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("-exportArchive", result.stdout)
        self.assertIn("/out/Runner.xcarchive ", result.stdout)
        self.assertNotIn("altool", result.stdout)

    def test_no_file_says_so(self):
        result = self.upload(None)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no ipa or pkg", result.stderr)


if __name__ == "__main__":
    unittest.main()
