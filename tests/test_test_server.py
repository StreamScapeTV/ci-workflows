"""scripts/ci/test_server.py (Agent State NS-25.9): each step of a start, and reset, with a stand-in for docker."""
from __future__ import annotations

import http.server
import signal
import subprocess
import sys
import threading
import time
import unittest

from tests.server_fixture import RUNNER, Box

SEED = """#!/usr/bin/env bash
echo "seed $TEST_SERVER_PORT_API ${MODE:-} $TEST_SERVER_URL" >> "$STUB_LOG"
if test -n "${STUB_SEED_FAILS:-}"; then echo "no such table"; exit 3; fi
echo "key: made-up-key" > "$TEST_SERVER_SIGN_IN_FILE"
"""
SETTINGS = """  compose: compose.yaml
  profiles:
    - helpers
  ports:
    - api
    - mail-in
  seed: seed.sh
  sign_in: admin / local-test
  notes: notes.md
  variants:
    - sso: MODE=sso, not filled
    - cluster: profile cluster
"""


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200 if self.path == "/health" else 503)
        self.end_headers()

    def log_message(self, *args):
        pass


class Start(unittest.TestCase):
    def box(self, settings: str = SETTINGS) -> Box:
        box = Box(self)
        box.file("seed.sh", SEED, executable=True)
        box.file("notes.md", "Read docs/lab.md.\n")
        box.commit(settings)
        return box

    def passed(self, said: subprocess.CompletedProcess) -> None:
        self.assertEqual(said.returncode, 0, said.stdout + said.stderr)

    def steps(self, box: Box) -> list:
        return [line for line in box.calls() if not line.startswith("docker compose -f")]

    def test_compose_is_started_filled_and_described(self):
        box = self.box()
        self.passed(box.run("start"))
        self.assertEqual(self.steps(box), [
            "docker compose -p lab -f compose.yaml --profile helpers up -d --build --wait",
            "COMPOSE_PROJECT_NAME=lab", "TEST_SERVER_PORT_API=20700", "TEST_SERVER_PORT_MAIL_IN=20701",
            "TEST_SERVER_URL=http://localhost:20700", "seed 20700  http://localhost:20700"])
        self.assertEqual(box.facts.read_text().splitlines(), [
            "api: localhost:20700", "mail-in: localhost:20701", "Sign in: admin / local-test", "key: made-up-key",
            "Data back to the start: agent-client work test-server --reset",
            "Variants: sso (not filled), cluster", "Read docs/lab.md."])

    def test_a_variant_has_its_env_or_its_profiles(self):
        box = self.box()
        self.passed(box.run("start", TEST_SERVER_VARIANT="sso", TEST_SERVER_FIRST_PORT="20710"))
        self.assertIn("MODE=sso", box.calls())
        self.assertIn("TEST_SERVER_PORT_API=20710", box.calls())
        self.assertEqual([line for line in box.calls() if line.startswith("seed")], [])
        self.assertIn("Variant sso (not filled)\napi: localhost:20710\n", box.facts.read_text())
        self.assertNotIn("Data back", box.facts.read_text())
        self.passed(box.run("start", TEST_SERVER_VARIANT="cluster"))
        self.assertIn("docker compose -p lab -f compose.yaml --profile cluster up -d --build --wait", box.calls())
        self.assertIn("--reset --variant cluster", box.facts.read_text())
        said = box.run("start", TEST_SERVER_VARIANT="other")
        self.assertIn("has no variant other (the variants: sso, cluster)", said.stderr)

    def failed(self, box: Box, said: subprocess.CompletedProcess, step: str, *words: str) -> None:
        self.assertEqual(said.returncode, 1, said.stdout + said.stderr)
        self.assertIn(f"the step {step} failed", said.stderr.splitlines()[-1])
        for word in words:
            self.assertIn(word, said.stdout + said.stderr)
        self.assertIn("log of lab-db-1 (Up 2 minutes (unhealthy)):\ndatabase system is broken", said.stdout)
        self.assertNotIn("log of lab-web-1", said.stdout)
        self.assertEqual(box.calls()[-3:], [
            "docker compose -p lab down -v --remove-orphans",
            "docker ps -aq --filter label=com.docker.compose.project=lab", "docker rm -f -v c9"])
        self.assertFalse(box.facts.exists())

    def test_a_start_that_fails_says_so_and_leaves_nothing(self):
        box = self.box()
        self.failed(box, box.run("start", STUB_UP_FAILS="1"), "start", "container lab-db-1 is unhealthy")
        self.assertEqual([line for line in box.calls() if line.startswith("seed")], [])

    def test_a_seed_that_fails_says_so_and_leaves_nothing(self):
        box = self.box()
        self.failed(box, box.run("start", STUB_SEED_FAILS="1"), "seed", "no such table", "exit 3")

    def test_ready_by_a_path_of_the_first_port(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = str(server.server_address[1])
        box = self.box("  compose: compose.yaml\n  ports:\n    - api\n  ready: /health\n")
        self.passed(box.run("start", TEST_SERVER_FIRST_PORT=port))
        box.commit("  compose: compose.yaml\n  ports:\n    - api\n  ready: /never\n")
        said = box.run("start", TEST_SERVER_FIRST_PORT=port, TEST_SERVER_READY_SECONDS="1")
        self.failed(box, said, "ready", f"http://127.0.0.1:{port}/never did not answer within 1 seconds")

    def test_a_start_script_instead_of_compose(self):
        box = self.box()
        box.file("up.sh", '#!/usr/bin/env bash\necho "up $TEST_SERVER_PORT_API" >> "$STUB_LOG"\n'
                          'sleep 30 &\necho "token: t1" > "$TEST_SERVER_SIGN_IN_FILE"\n', executable=True)
        box.commit("  start: up.sh\n  ports:\n    - api\n  seed: seed.sh\n")
        began = time.monotonic()
        self.passed(box.run("start"))
        self.assertLess(time.monotonic() - began, 20, "what the script leaves running does not hold the start")
        self.assertEqual(box.calls(), ["up 20700", "seed 20700  http://localhost:20700"])
        self.assertIn("Sign in: token: t1\nkey: made-up-key\n", box.facts.read_text())
        self.passed(box.run("reset"))
        self.assertIn("Sign in: token: t1\nkey: made-up-key\n", box.facts.read_text())

    def test_reset_fills_again_and_starts_nothing(self):
        box = self.box()
        self.passed(box.run("start"))
        self.passed(box.run("reset", TEST_SERVER_RESET="run-me again"))
        self.assertEqual(box.calls(), ["seed 20700  http://localhost:20700"])
        self.assertIn("Data back to the start: run-me again", box.facts.read_text())
        said = box.run("reset", STUB_SEED_FAILS="1")
        self.assertEqual(said.returncode, 1)
        self.assertIn("the step seed failed", said.stderr)
        self.assertEqual(box.calls(), ["seed 20700  http://localhost:20700"])
        self.assertIn("is not filled", box.run("reset", TEST_SERVER_VARIANT="sso").stderr)
        box.commit("  compose: compose.yaml\n")
        self.assertIn("has no seed", box.run("reset").stderr)

    def test_the_facts_are_cut_at_4000_characters(self):
        box = self.box()
        box.file("notes.md", "x" * 5000)
        self.passed(box.run("start"))
        self.assertEqual(len(box.facts.read_text()), 4000)
        self.assertTrue(box.facts.read_text().endswith("(cut after 4000 characters)\n"))

    def test_a_stopped_start_removes_what_it_started(self):
        box = self.box()
        box.file("up.sh", '#!/usr/bin/env bash\ntrap "echo ended >> $STUB_LOG; exit 1" TERM\n'
                          'echo up >> "$STUB_LOG"\nfor i in {1..300}; do sleep 0.1; done\n', executable=True)
        box.commit("  start: up.sh\n")
        box.log.write_text("")
        process = subprocess.Popen([sys.executable, str(RUNNER), "start"], cwd=box.project, env=box.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(200):
            if "up" in box.calls():
                break
            time.sleep(0.1)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=20), 128 + signal.SIGTERM)
        self.assertEqual(box.calls()[:3], ["up", "ended", "docker compose -p lab down -v --remove-orphans"])


if __name__ == "__main__":
    unittest.main()
