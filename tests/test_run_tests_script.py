from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/run_tests.py"


def load_script():
    spec = importlib.util.spec_from_file_location("run_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PinnedEnvironmentFilesTests(unittest.TestCase):
    def test_interpreter_is_pinned_to_3_12(self):
        self.assertEqual((ROOT / ".python-version").read_text(encoding="utf-8").strip(), "3.12")

    def test_requirements_pin_pyyaml_exactly(self):
        lines = (ROOT / "requirements-test.txt").read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(line.startswith("PyYAML==") for line in lines), lines)


class RunTestsScriptTests(unittest.TestCase):
    def setUp(self):
        self.module = load_script()

    def test_missing_interpreter_exits_with_a_clear_message(self):
        with mock.patch.object(self.module.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit) as raised:
                self.module.find_interpreter("3.99")
        self.assertIn("python3.99", str(raised.exception))
        self.assertIn(".python-version", str(raised.exception))

    def test_venv_has_pyyaml_and_is_reused(self):
        version = self.module.pinned_version()
        interpreter = self.module.find_interpreter(version)
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"CI_TEST_VENV_ROOT": root}):
            python = self.module.ensure_venv(interpreter, version)
            self.assertTrue(str(python).startswith(root))
            subprocess.run([str(python), "-c", "import yaml"], check=True)
            marker = python.parents[1] / ".ready"
            self.assertTrue(marker.exists())
            stamp = marker.stat().st_mtime_ns
            with mock.patch.object(self.module.subprocess, "run") as run:
                again = self.module.ensure_venv(interpreter, version)
            run.assert_not_called()
            self.assertEqual(again, python)
            self.assertEqual(marker.stat().st_mtime_ns, stamp)

    def test_main_passes_arguments_to_unittest(self):
        with mock.patch.object(self.module, "find_interpreter", return_value="py"), \
                mock.patch.object(self.module, "ensure_venv", return_value=Path("/venv/bin/python")), \
                mock.patch.object(self.module.subprocess, "run") as run:
            run.return_value.returncode = 3
            code = self.module.main(["tests.test_x", "-v"])
        self.assertEqual(code, 3)
        run.assert_called_once_with(["/venv/bin/python", "-m", "unittest", "tests.test_x", "-v"], cwd=self.module.ROOT)

    def test_main_defaults_to_discover(self):
        with mock.patch.object(self.module, "find_interpreter", return_value="py"), \
                mock.patch.object(self.module, "ensure_venv", return_value=Path("/venv/bin/python")), \
                mock.patch.object(self.module.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.module.main([])
        self.assertEqual(run.call_args.args[0][2:], ["unittest", "discover", "-s", "tests", "-t", "."])


if __name__ == "__main__":
    unittest.main()
