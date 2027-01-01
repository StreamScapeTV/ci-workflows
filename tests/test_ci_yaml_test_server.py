"""ci.yaml test_server (Agent State NS-25.9): what the check of the file refuses, and the description the client reads."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest

from tests.test_server_fixture import ROOT, Box

sys.path.insert(0, str(ROOT / "scripts/ci"))
import ci_yaml  # noqa: E402
import ci_yaml_test_server  # noqa: E402

FULL = """  compose: compose.yaml
  profiles:
    - helpers
  ports:
    - api
    - mail
  ready: /health
  seed: seed.sh
  sign_in: admin@example.com / local-test
  notes: notes.md
  needs: kvm
  variants:
    - sso: AUTH=sso,a, not filled
    - cluster: profile helpers, profile cluster
"""


def check(box: Box, **env: str) -> subprocess.CompletedProcess:
    box.log.write_text("")
    return subprocess.run([sys.executable, str(ROOT / "scripts/ci/ci_yaml.py"), "check"], cwd=box.project,
                          env={**box.env, **env}, capture_output=True, text=True, timeout=30)


class Description(unittest.TestCase):
    def test_the_section_as_json(self):
        box = Box(self)
        box.file("seed.sh", "true\n")
        box.file("notes.md", "n\n")
        box.commit(FULL)
        said = box.run("describe")
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertEqual(json.loads(said.stdout), {
            "compose": "compose.yaml", "start": "", "profiles": ["helpers"], "ports": ["api", "mail"],
            "ready": "/health", "seed": "seed.sh", "sign_in": "admin@example.com / local-test", "notes": "notes.md",
            "needs": "kvm", "variants": [
                {"name": "sso", "profiles": [], "env": {"AUTH": "sso,a"}, "filled": False},
                {"name": "cluster", "profiles": ["helpers", "cluster"], "env": {}, "filled": True}]})

    def test_without_the_section_it_is_empty(self):
        box = Box(self)
        box.file("ci.yaml", "secrets:\n")
        box.git("commit", "-qam", "x")
        self.assertEqual(box.run("describe").stdout.strip(), "{}")

    def test_the_example_and_the_schema_name_the_same_keys(self):
        schema = json.loads((ROOT / "docs/ci.schema.json").read_text())["properties"]["test_server"]
        self.assertEqual(tuple(schema["properties"]), ci_yaml_test_server.KEYS)
        lines = (ROOT / "docs/ci.example.yaml").read_text().splitlines()
        start = lines.index("#   test_server:")
        example = "\n".join(line[4:] for line in lines[start:lines.index("secrets:")])
        self.assertEqual(set(ci_yaml.parse(example)["test_server"]), set(ci_yaml_test_server.KEYS) - {"start"})


class Refusals(unittest.TestCase):
    def refused(self, box: Box, message: str) -> None:
        for said in (check(box), box.run("start")):
            self.assertEqual(said.returncode, 2, said.stdout + said.stderr)
            self.assertIn(message, said.stderr)
        self.assertEqual([line for line in box.calls() if " up " in line], [])

    def test_the_section(self):
        cases = {
            "  ports:\n    - api\n": "exactly one of 'compose: FILE' or 'start: SCRIPT'",
            "  compose: compose.yaml\n  start: compose.yaml\n": "exactly one of",
            "  compose: other.yaml\n": "test_server.compose names other.yaml, which is not a tracked file",
            "  compose: compose.yaml\n  seed: none.sh\n": "test_server.seed names none.sh, which is not a tracked",
            "  compose: compose.yaml\n  image: x\n": "'image' is not a key of test_server:",
            "  compose: compose.yaml\n  ports:\n    - api\n    - api\n": "names one port twice",
            "  compose: compose.yaml\n  ports:\n    - a-b\n    - a_b\n": "names one port twice",
            "  compose: compose.yaml\n  variants:\n    - a: X=1\n    - a: X=2\n": "names one variant twice",
            "  compose: compose.yaml\n  variants:\n    - a: nothing\n": "needs lines of '- NAME: profile",
            "  compose: compose.yaml\n  variants:\n    - a: COMPOSE_PROJECT_NAME=x\n": "needs lines of '- NAME",
            "  compose: compose.yaml\n  needs: gpu\n": "needs the word kvm",
            "  compose: compose.yaml\n  ready: /x\n": "name it under 'ports:'",
            "  start: compose.yaml\n  profiles:\n    - a\n": "profiles are for 'compose:'",
        }
        for settings, message in cases.items():
            with self.subTest(settings=settings):
                box = Box(self)
                box.commit(settings)
                self.refused(box, message)

    def test_an_empty_section_and_walk_lab_server_beside_it(self):
        box = Box(self)
        box.commit("")
        self.refused(box, "exactly one of")
        box.commit("  compose: compose.yaml\n", "walk_lab:\n  server: compose.yaml\n")
        self.refused(box, "test_server replaces walk_lab.server: remove 'walk_lab:'")

    def compose(self, text: str, **env: str) -> subprocess.CompletedProcess:
        box = Box(self, "  compose: compose.yaml\n  ports:\n    - api\n")
        box.file("compose.yaml", text)
        return check(box, **env)

    def test_the_text_of_a_compose_file(self):
        service = "services:\n  web:\n    image: x\n"
        fixed = ['- "8080:80"', "- 127.0.0.1:8080:80", '- "${PORT:-8080}:80"', '- "[::1]:8080:80"',
                 "- published: 8080\n        target: 80", '- "8000-8001:80-81"']
        for entry in fixed:
            with self.subTest(entry=entry):
                said = self.compose(f"{service}    ports:\n      {entry}\n")
                self.assertEqual(said.returncode, 2, said.stderr)
                self.assertIn('has a fixed host port', said.stderr)
                self.assertIn('"127.0.0.1:${TEST_SERVER_PORT_API:-}:CONTAINER_PORT"', said.stderr)
        said = self.compose(f"{service}    container_name: web\n")
        self.assertIn("sets container_name: remove it", said.stderr)
        self.assertIn('has a fixed host port', self.compose(f'{service}    ports: ["80:80"]\n').stderr)
        free = ('- "127.0.0.1::3128"', '- "80"', "- 80", '- "127.0.0.1:${LAB_PORT:-}:8006"',
                '- "${BIND:-127.0.0.1}:${TEST_SERVER_PORT_API:-18057}:8055"', '- "${TEST_SERVER_PORT_API}:80/tcp"',
                "- target: 80\n        published: ${TEST_SERVER_PORT_API}")
        said = self.compose(f"{service}    ports:\n" + "".join(f"      {entry}\n" for entry in free)
                            + "    # container_name: x\n    environment:\n      - A=1:2\n")
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn("compose.yaml checked as text", said.stderr)

    def test_what_docker_compose_config_resolves_counts_where_docker_is(self):
        def config(port: str, more: str = "") -> str:
            return json.dumps({"services": {"web": {"ports": [{"target": 80, "published": port}], **json.loads(
                more or "{}")}}})
        said = self.compose("services: {}\n", STUB_CONFIG=config("8080"))
        self.assertIn("has a fixed host port (the host port 8080)", said.stderr)
        said = self.compose("services: {}\n", STUB_CONFIG=config("", '{"container_name": "web"}'))
        self.assertIn("sets container_name", said.stderr)
        # a published name resolves to the number the check gave it
        said = self.compose('# "${TEST_SERVER_PORT_API}:80"\n', STUB_CONFIG=config("64000"))
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn("checked with docker compose config", said.stderr)


if __name__ == "__main__":
    unittest.main()
