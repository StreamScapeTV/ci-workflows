from __future__ import annotations

from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import apple_signing_keychain as step  # noqa: E402

# Only the runner-level safety net may write the user's lists (it puts them back as it found them).
SAFETY_NET = "scripts/ci/macos_keychain_guard.py"
_GAP = r"(?:\\\n|[^\n])*?"  # anything up to the end of the command, across `\\` line continuations
SETS_USER_LIST = re.compile(
    r"(default-keychain|list-keychains)" + _GAP + r"(['\"\s])-s\b|(['\"])-s\3" + _GAP + r"(default-keychain|list-keychains)"
    r"|\bsetup_ci\b")  # fastlane setup_ci makes its own default keychain


class SigningKeychainTests(unittest.TestCase):
    def make(self):
        calls: list[list[str]] = []
        keychain = step.SigningKeychain(Path("/run/temp/central-apple-signing-v1/signing.keychain-db"),
                                        lambda argv: calls.append(argv) or b"")
        return keychain, calls

    def test_every_command_names_the_one_keychain_and_none_changes_a_list(self) -> None:
        keychain, calls = self.make()
        password = keychain.create()
        keychain.import_p12(Path("/run/temp/identity.p12"), "p12-pass")
        keychain.allow_apple_tools()
        keychain.identities()
        keychain.delete()
        path = str(keychain.path)
        self.assertEqual([c[1] for c in calls], ["create-keychain", "unlock-keychain", "set-keychain-settings", "import",
                                                 "set-key-partition-list", "find-identity", "delete-keychain"])
        for call in calls:
            self.assertIn(path, call)
            self.assertNotIn(call[1], ("default-keychain", "list-keychains"))
        self.assertEqual(calls[0][3], password)

    def test_build_tools_get_the_keychain_explicitly_and_scripts_get_the_environment(self) -> None:
        keychain, _ = self.make()
        keychain.create("pw")
        self.assertEqual(keychain.codesign_flags(), ["--keychain", str(keychain.path)])
        self.assertEqual(keychain.xcodebuild_arguments(), [f"OTHER_CODE_SIGN_FLAGS=--keychain {keychain.path}"])
        self.assertEqual(keychain.environment(), {"CI_SIGNING_KEYCHAIN": str(keychain.path),
                                                  "CI_SIGNING_KEYCHAIN_PASSWORD": "pw"})

    def test_relative_or_foreign_paths_and_use_before_create_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            step.SigningKeychain(Path("relative.keychain-db"), lambda argv: b"")
        keychain, _ = self.make()
        with self.assertRaises(RuntimeError):
            keychain.environment()


class NoUserKeychainListChangeTests(unittest.TestCase):
    def test_no_script_or_workflow_sets_the_default_or_search_list(self) -> None:
        offenders = []
        for base in ("scripts", ".github", "actions"):
            for path in sorted((ROOT / base).rglob("*")) if (ROOT / base).is_dir() else []:
                relative = path.relative_to(ROOT).as_posix()
                if not path.is_file() or relative == SAFETY_NET or path.suffix in (".png", ".pyc", ".zip"):
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                for match in SETS_USER_LIST.finditer(text):
                    offenders.append(f"{relative}:{text.count(chr(10), 0, match.start()) + 1}")
        self.assertEqual(offenders, [])

    def test_the_detector_finds_the_forms_it_must_refuse(self) -> None:
        for line in ('security default-keychain -d user -s "$K"', "['security','list-keychains','-d','user','-s',k]",
                     '_call(["security","default-keychain","-d","user","-s",x])', "security list-keychains -s $K"):
            self.assertTrue(SETS_USER_LIST.search(line), line)
        self.assertFalse(SETS_USER_LIST.search('security default-keychain -d user'))

    def test_the_detector_finds_multi_line_shell_and_fastlane_setup_ci(self) -> None:
        for text in ('security default-keychain -d user \\\n  -s "$K"', 'security list-keychains \\\n  -d user \\\n  -s "$K"',
                     'security \'-s\' \\\n  default-keychain "$K"', "lane :x do\n  setup_ci\nend", "setup_ci(force: true)"):
            self.assertTrue(SETS_USER_LIST.search(text), text)
        self.assertFalse(SETS_USER_LIST.search('security default-keychain \\\n  -d user\nsecurity find-identity -s'))
        self.assertFalse(SETS_USER_LIST.search("setup_ci_helper"))

    def test_the_repository_workflow_residue_check_covers_the_signing_directory(self) -> None:
        text = (ROOT / ".github/workflows/repository.yml").read_text(encoding="utf-8")
        loop = text[text.index("for private_device_path in"):text.index("repository CI physical-device private residue cleanup failed")]
        self.assertIn('"${RUNNER_TEMP}/central-apple-signing-v1" \\\n', loop)
        self.assertIn('"${RUNNER_TEMP}/central-apple-signing-v1/signing.keychain-db"', loop)


if __name__ == "__main__":
    unittest.main()
