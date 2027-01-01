"""A checkout with a ci.yaml and a stand-in for docker, for the tests of test_server (NS-25.9)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/ci/test_server.py"

# Logs "docker <args>"; STUB_* say what it answers. Without STUB_CONFIG `compose config` fails, as without docker.
DOCKER = r"""#!/usr/bin/env bash
printf 'docker %s\n' "$*" >> "${STUB_LOG}"
case "$*" in
  *" config --format json") test -n "${STUB_CONFIG:-}" || exit 1
    sed "s/MARK/${TEST_SERVER_PORT_API:-}/g" <<< "${STUB_CONFIG}" ;;
  *" up -d "*) env | grep -E '^(TEST_SERVER_(PORT_|URL)|COMPOSE_PROJECT_NAME|MODE)' | sort >> "${STUB_LOG}"
    if test -n "${STUB_UP_FAILS:-}"; then echo "container lab-db-1 is unhealthy"; exit 1; fi ;;
  "ps -a --filter"*) printf 'c1\tlab-db-1\tUp 2 minutes (unhealthy)\nc2\tlab-web-1\tUp 2 minutes (healthy)\n' ;;
  "logs "*) echo "database system is broken" ;;
  "ps -aq "*) echo c9 ;;
esac
"""
COMPOSE = """services:
  web:
    image: example
    ports:
      - "127.0.0.1:${TEST_SERVER_PORT_API:-}:80"
      - "127.0.0.1:${TEST_SERVER_PORT_MAIL}:25"
"""


class Box:
    def __init__(self, test: unittest.TestCase, settings: str = "  compose: compose.yaml\n") -> None:
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.project, self.log, self.facts = base / "project", base / "stub.log", base / "out/facts.txt"
        self.project.mkdir()
        self.write(base / "bin/docker", DOCKER, executable=True)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("CI_", "TEST_SERVER_", "GIT_", "WALK_LAB_", "COMPOSE_"))}
        self.env.update(PATH=f"{base / 'bin'}{os.pathsep}{self.env['PATH']}", STUB_LOG=str(self.log),
                        COMPOSE_PROJECT_NAME="lab", TEST_SERVER_FIRST_PORT="20700", TEST_SERVER_FACTS=str(self.facts))
        self.git("init", "-q")
        self.file("compose.yaml", COMPOSE)
        self.commit(settings)

    def write(self, path: Path, text: str, executable: bool = False) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if executable:
            path.chmod(0o755)

    def file(self, name: str, text: str, executable: bool = False) -> None:
        self.write(self.project / name, text, executable)

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.project), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, env=self.env, capture_output=True)

    def commit(self, settings: str, more: str = "") -> None:
        self.file("ci.yaml", f"{more}test_server:\n{settings}")
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        self.log.write_text("")
        return subprocess.run([sys.executable, str(RUNNER), *args], cwd=self.project, env={**self.env, **env},
                              capture_output=True, text=True, timeout=60)

    def calls(self) -> list:
        return self.log.read_text().splitlines()
