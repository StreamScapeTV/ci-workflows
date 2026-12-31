"""The debug symbols of a store release go to Sentry (CW#1349), with a stand-in sentry-cli: nothing contacts Sentry."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import platform
import shutil
import sys
import unittest

from tests.release_fixture import Project, machine
from tests.xcode_fixture import ROOT, XcodeCase

sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_yaml  # noqa: E402

TOKEN = "stand-in-sentry-token"
SETTING = "release:\n  sentry_project: example-app\n"
# Logs its arguments and whether it got the token and the address; never the token.
CLI = """#!/usr/bin/env bash
echo "sentry-cli $* url=${SENTRY_URL} token=${SENTRY_AUTH_TOKEN:+set}" >> "${SENTRY_LOG}"
exit "${SENTRY_EXIT:-0}"
"""


def stand_in(folder: Path) -> dict:
    """The environment in which quality-tools.sh installs the stand-in."""
    cli = folder / "sentry-cli-stand-in"
    cli.write_text(CLI)
    arch = {"x86_64": "amd64", "AMD64": "amd64"}.get(platform.machine(), "arm64")
    row = ["sentry-cli", "0", f"{platform.system().lower()}_{arch}", "file", cli.as_uri(),
           hashlib.sha256(cli.read_bytes()).hexdigest()]
    (folder / "tools.tsv").write_text("\t".join(row) + "\n")
    return {"CI_QUALITY_TOOLS_TABLE": str(folder / "tools.tsv"), "SENTRY_LOG": str(folder / "sentry.log")}


def calls(folder: Path) -> list:
    log = folder / "sentry.log"
    return log.read_text().splitlines() if log.exists() else []


def upload(folder: str) -> str:
    return (f"sentry-cli debug-files upload --org streamscapetv --project example-app --no-sources {folder} "
            "url=https://de.sentry.io token=set")


class XcodeRelease(XcodeCase):
    def release(self, setting: str = SETTING, **env: str):
        self.files({**self.xcode_project(), "ci.yaml": setting})
        scripts = self.tmp / "scripts"
        if not scripts.exists():
            shutil.copytree(ROOT / "scripts/ci", scripts)
            (scripts / "publish/testflight.sh").write_text('mkdir -p "${CI_OUT}/App.xcarchive/dSYMs"\n'
                                                           'echo uploaded; exit "${STORE_EXIT:-0}"\n')
            (scripts / "publish/check-unpublished.sh").write_text("exit 0\n")
        shutil.rmtree(self.out, ignore_errors=True)  # each release is a new job
        self.out.mkdir()
        base = {"SENTRY_AUTH_TOKEN": TOKEN, "UPLOAD_GUARD_TOKEN": "g", "UPLOAD_GUARD_REPOSITORY": "o/r", "UPLOAD_GUARD_ALLOW_TAG": "", "CI_COMPILATION_CACHE_DIR": "", **stand_in(self.tmp)}
        return self.run_script(f"{scripts}/xcode/release.sh", **{**base, **env})

    def test_the_setting_and_a_token_upload_the_dsyms_of_the_archive(self) -> None:
        done = self.release()
        self.passed(done)
        self.assertEqual(calls(self.tmp), [upload(f"{self.out}/App.xcarchive/dSYMs")])
        self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_without_the_setting_nothing_runs(self) -> None:
        done = self.release("xcode:\n  build_minutes: 5\n")
        self.passed(done)
        self.assertEqual(calls(self.tmp), [])
        self.assertNotIn("Sentry", done.stdout)

    def test_no_token_and_a_failed_upload_are_warnings(self) -> None:
        for env, message, count in (({"SENTRY_AUTH_TOKEN": ""}, "there is no SENTRY_AUTH_TOKEN", 0),
                                    ({"SENTRY_EXIT": "1"}, "the upload failed", 1)):
            with self.subTest(message=message):
                (self.tmp / "sentry.log").unlink(missing_ok=True)
                done = self.release(**env)
                self.passed(done)
                self.assertIn(f"WARNING: the debug symbols of example-app 1.0 are not in Sentry: {message}", done.stdout)
                self.assertEqual(len(calls(self.tmp)), count)
                self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_a_refused_store_upload_sends_nothing(self) -> None:
        self.assertNotEqual(self.release(STORE_EXIT="1").returncode, 0)
        self.assertEqual(calls(self.tmp), [])


class FlutterRelease(unittest.TestCase):
    def release(self, target: str, stage: str = "release"):
        box = Project(SETTING)
        libs = box.project / "build/app/intermediates/merged_native_libs/release"
        libs.mkdir(parents=True)
        (libs / "libapp.so").write_text("elf")
        env = {} if target == "android" else {**machine(), "CI_YAML_MAPPED": ""}
        result, _ = box.release(target, stage, SENTRY_AUTH_TOKEN=TOKEN, **stand_in(box.root), **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        return box, result

    def test_android_uploads_the_native_libraries_of_the_build(self) -> None:
        box, _ = self.release("android")
        self.assertEqual(calls(box.root), [upload(f"{box.out}/symbols")])

    def test_a_release_check_sends_nothing(self) -> None:
        box, _ = self.release("android", "release-check")
        self.assertEqual(calls(box.root), [])

    def test_ios_warns_when_the_archive_has_no_dsyms(self) -> None:
        box, result = self.release("ios")
        self.assertIn(f"there is no folder {box.out}/Runner.xcarchive/dSYMs", result.stdout)
        self.assertEqual(calls(box.root), [])


class Names(unittest.TestCase):
    def test_who_gets_the_token(self) -> None:
        def needed(kind: str, target: str, stage: str = "release") -> bool:
            return ci_yaml.needed("SENTRY_AUTH_TOKEN", kind, stage, target, True)
        for target in ("android", "ios", "macos"):
            self.assertTrue(needed("flutter", target), target)
        self.assertTrue(needed("xcode", "tvos"))
        for kind, target, stage in (("flutter", "web", "release"), ("gradle", "", "release"), ("xcode", "", "release-check")):
            self.assertFalse(needed(kind, target, stage), (kind, target, stage))

    def test_an_empty_mapped_token_fails_nothing(self) -> None:
        mapping = {"SENTRY_AUTH_TOKEN": "XYZ"}
        self.assertEqual(ci_yaml.missing(mapping, {}, "xcode", "release", "", True), [])
        self.assertIn("XYZ", ci_yaml.store_names(mapping))

    def test_the_project_name_is_a_slug(self) -> None:
        with self.assertRaises(ci_yaml.CiYamlError):
            ci_yaml.parse("release:\n  sentry_project: Two Words\n")
        schema = json.loads((ROOT / "docs/ci.schema.json").read_text())
        self.assertIn("sentry_project", schema["properties"]["release"]["properties"])


if __name__ == "__main__":
    unittest.main()
