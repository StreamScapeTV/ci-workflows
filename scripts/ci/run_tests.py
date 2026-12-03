#!/usr/bin/env python3
"""Run the source test suite in a venv built from the pinned interpreter and requirements.

The interpreter is the version in .python-version (major.minor) and the packages are those in
requirements-test.txt, so every machine and the hosted workflow run the same environment. The venv
lives outside the checkout (keyed by interpreter and requirements) and is reused while both are
unchanged. Arguments after the script name go to `python -m unittest`; with none it runs
`discover -s tests -t .`.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def pinned_version() -> str:
    return (ROOT / ".python-version").read_text(encoding="utf-8").strip()


def find_interpreter(version: str) -> str:
    found = shutil.which(f"python{version}")
    if not found:
        sys.exit(f"run_tests: python{version} (from .python-version) is not on PATH; install it")
    return found


def ensure_venv(interpreter: str, version: str) -> Path:
    requirements = ROOT / "requirements-test.txt"
    key = hashlib.sha256(f"{version}\n".encode() + requirements.read_bytes()).hexdigest()[:16]
    venv = Path(os.environ.get("CI_TEST_VENV_ROOT", tempfile.gettempdir())) / f"ci-workflows-test-venv-{key}"
    python = venv / "bin" / "python"
    if (venv / ".ready").exists() and python.exists():
        return python
    shutil.rmtree(venv, ignore_errors=True)
    subprocess.run([interpreter, "-m", "venv", str(venv)], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--quiet", "-r", str(requirements)], check=True)
    (venv / ".ready").write_text("ok\n", encoding="utf-8")
    return python


def main(argv: list[str]) -> int:
    version = pinned_version()
    python = ensure_venv(find_interpreter(version), version)
    args = argv or ["discover", "-s", "tests", "-t", "."]
    return subprocess.run([str(python), "-m", "unittest", *args], cwd=ROOT).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
