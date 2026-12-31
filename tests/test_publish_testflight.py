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
    def upload(self, name: str | None, github: bool = True, **stubs: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            for tool, body in {**STUBS, **stubs}.items():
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

    def test_a_version_and_build_the_store_has_passes_without_an_upload(self):
        for state in ("VALID", "PROCESSING"):
            with self.subTest(state):
                result = self.builds('echo \'{"data":[{"id":"1","attributes":{"processingState":"%s"}}]}\'' % state)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("already released, not uploaded again", result.stdout)
                self.assertNotIn("--upload-app", result.stdout)

    def builds(self, answer: str, apps: str = 'echo \'{"data":[{"id":"1"}]}\'') -> subprocess.CompletedProcess:
        return self.upload("Runner.ipa", curl=f'case "$*" in *"apps?filter"*) {apps} ;; *) {answer} ;; esac')

    def test_a_lookup_that_gives_no_clear_answer_or_a_refused_build_is_never_released(self):
        none = 'echo \'{"data":[]}\''
        refused = 'echo \'{"data":[{"id":"1","attributes":{"processingState":"INVALID"}}]}\''
        cases = [("exit 22", {}, "could not be asked"), ("echo '<html>'", {}, "cannot be read"),
                 ("echo '{}'", {}, "cannot be read"), (refused, {}, "not usable (INVALID)"),
                 (none, {"apps": "exit 22"}, "could not be asked"), (none, {"apps": none}, "has no app")]
        for answer, apps, why in cases:
            with self.subTest(why, answer=answer):
                result = self.builds(answer, **apps)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(why, result.stderr)
                self.assertNotIn("already released", result.stdout)
                self.assertNotIn("--upload-app", result.stdout)

    def test_on_a_machine_only_apples_answer_naming_this_build_is_a_repeat(self):
        plutil = 'case "$*" in *ShortVersion*) echo 1.4.0 ;; *Version*) echo 42 ;; esac'
        redundant = "Redundant Binary Upload. You've already uploaded a build with build number '{}' for version number '{}'."
        train = 'Redundant Binary Upload. There already exists a binary upload with build version "42" for train "1.4.0"'
        cases = [(redundant.format(42, "1.4.0"), 0), (train, 0), (redundant.format(142, "1.4.0"), 70),
                 (redundant.format(42, "1.4.01"), 70), (redundant.format(42, "1.4"), 70),
                 ("The bundle version must be higher than the previously uploaded version", 70)]
        for answer, code in cases:
            with self.subTest(answer=answer):
                xcodebuild = f"cat <<'END' >&2\nerror: {answer}\nEND\nexit 70"
                result = self.upload(None, github=False, plutil=plutil, xcodebuild=xcodebuild)
                self.assertEqual(result.returncode, code, result.stdout)
                self.assertIn(answer, result.stdout)

    def test_a_failed_text_for_testers_does_not_fail_the_upload(self):
        result = self.upload("Runner.ipa")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(result.stdout.index("--upload-app"), result.stdout.index("WARNING: What to Test is not set"))

    def test_no_file_says_so(self):
        result = self.upload(None)
        self.assertEqual(result.returncode, 2)
        self.assertIn("no ipa or pkg", result.stderr)


if __name__ == "__main__":
    unittest.main()
