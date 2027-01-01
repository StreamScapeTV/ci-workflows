#!/usr/bin/env python3
"""The one test server of a project, from test_server: of its ci.yaml (Agent State NS-25.9). The client's job
`test-server` and walk-lab.sh both run it, in the project's checkout. It never chooses a machine, and calls no adb or ssh.

    test_server.py describe [--dir D]   the section as JSON, {} without one
    test_server.py start [--dir D]      start, wait until ready, fill, write the facts
    test_server.py reset [--dir D]      run seed again (the data back to the start), write the facts

start and reset read COMPOSE_PROJECT_NAME, TEST_SERVER_FIRST_PORT (the ports are numbered from it), TEST_SERVER_FACTS
(the file that gets the facts), and optionally TEST_SERVER_VARIANT, TEST_SERVER_RESET (what the facts say about bringing
the data back) and TEST_SERVER_READY_SECONDS (600).
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ci_yaml  # noqa: E402
import ci_yaml_test_server as section  # noqa: E402
from ci_yaml_names import CiYamlError  # noqa: E402

FACTS = 4000
LINES = 20


class Failed(Exception):
    def __init__(self, why: str, last: list | None = None) -> None:
        super().__init__(why)
        self.last = last or []


def run(argv: list, root: str, env: dict) -> None:
    """Runs one step's command, shows its output, and raises Failed with its last lines."""
    last: collections.deque = collections.deque(maxlen=LINES)
    # a file, not a pipe: what the command leaves running may hold the output open
    with tempfile.NamedTemporaryFile() as log, open(log.name, "rb") as reader:
        def show() -> None:
            for line in reader.read().decode("utf-8", "replace").splitlines():
                print(line, flush=True)
                last.append(line)
        try:
            process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        except OSError as error:
            raise Failed(f"{argv[0]} cannot be run: {error.strerror}") from None
        try:
            while process.poll() is None:
                show()
                time.sleep(0.2)
        finally:  # a stopped start does not go on starting while its containers are removed
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
        show()
    if process.returncode:
        raise Failed(f"exit {process.returncode}", list(last))


def script(path: str, root: str) -> list:
    return [f"./{path}"] if os.access(os.path.join(root, path), os.X_OK) else ["bash", path]


def docker(*args: str) -> str:
    """The output of a docker command that only helps (diagnosis, removal); "" when it fails."""
    try:
        said = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace", check=False, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return said.stdout if said.returncode == 0 else ""


def unhealthy_logs(name: str) -> None:
    listed = docker("ps", "-a", "--filter", f"label=com.docker.compose.project={name}", "--format",
                    "{{.ID}}\t{{.Names}}\t{{.Status}}")
    for line in listed.splitlines():
        identity, container, status = (line.split("\t") + ["", ""])[:3]
        stopped = status.startswith("Exited") and not status.startswith("Exited (0)")
        if stopped or status.startswith("Restarting") or "unhealthy" in status or "health: starting" in status:
            print(f"test-server: log of {container} ({status}):")
            print(docker("logs", "--tail", str(LINES), identity), end="", flush=True)


def remove(name: str) -> None:
    """The containers, networks and volumes of the compose project."""
    docker("compose", "-p", name, "down", "-v", "--remove-orphans")
    left = docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={name}").split()
    if left:
        docker("rm", "-f", "-v", *left)


def answers(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5):
            return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def wait_ready(port: int, path: str, seconds: int) -> None:
    url, end = f"http://127.0.0.1:{port}{path}", time.monotonic() + seconds
    while not answers(url):
        if time.monotonic() >= end:
            raise Failed(f"{url} did not answer within {seconds} seconds")
        time.sleep(1)


class Server:
    def __init__(self, folder: str, env: dict) -> None:
        document = ci_yaml.load(folder)
        self.settings = document["test_server"]
        if not self.settings:
            raise CiYamlError("ci.yaml has no test_server: add the section with 'compose: FILE' or 'start: SCRIPT'")
        self.root = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"], capture_output=True,
                                   text=True, check=True).stdout.strip()
        missing = [key for key in ("COMPOSE_PROJECT_NAME", "TEST_SERVER_FIRST_PORT", "TEST_SERVER_FACTS")
                   if not env.get(key)]
        if missing or not env["TEST_SERVER_FIRST_PORT"].isdigit():
            raise CiYamlError("test_server.py needs " + (", ".join(missing) or "a number in TEST_SERVER_FIRST_PORT"))
        self.name, self.facts = env["COMPOSE_PROJECT_NAME"], os.path.abspath(env["TEST_SERVER_FACTS"])
        first = int(env["TEST_SERVER_FIRST_PORT"])
        self.ports = {port: first + number for number, port in enumerate(self.settings.get("ports", []))}
        described = section.description(self.settings)
        wanted = env.get("TEST_SERVER_VARIANT", "")
        self.variants = described["variants"]
        self.variant = next((one for one in self.variants if one["name"] == wanted), None)
        if wanted and not self.variant:
            names = ", ".join(one["name"] for one in self.variants) or "none"
            raise CiYamlError(f"ci.yaml test_server has no variant {wanted} (the variants: {names})")
        self.filled = not self.variant or self.variant["filled"]
        self.profiles = (self.variant or {}).get("profiles") or described["profiles"]
        self.again = env.get("TEST_SERVER_RESET") or ("agent-client work test-server --reset"
                                                      + (f" --variant {wanted}" if wanted else ""))
        self.seconds = int(env.get("TEST_SERVER_READY_SECONDS") or 600)
        self.env = {**env, **(self.variant or {}).get("env", {})}
        self.env.update({section.port_variable(port): str(number) for port, number in self.ports.items()})
        if self.ports:
            self.env["TEST_SERVER_URL"] = f"http://localhost:{next(iter(self.ports.values()))}"

    def sign_in_file(self, step: str) -> str:
        """Where the start or seed script writes sign-in lines that only it knows (a key it made)."""
        return f"{self.facts}.{step}-sign-in"

    def script_step(self, step: str) -> None:
        path = self.sign_in_file(step)
        remove_file(path)
        run(script(self.settings[step], self.root), self.root, {**self.env, "TEST_SERVER_SIGN_IN_FILE": path})

    def up(self) -> None:
        if "start" in self.settings:
            self.script_step("start")
            return
        profiles = [part for profile in self.profiles for part in ("--profile", profile)]
        run(["docker", "compose", "-p", self.name, "-f", self.settings["compose"], *profiles, "up", "-d", "--build",
             "--wait"], self.root, self.env)

    def start(self) -> int:
        how = section.check_compose(self.root, self.settings)
        if how:
            print(f"test-server: {how}", flush=True)
        os.makedirs(os.path.dirname(self.facts), exist_ok=True)
        for path in (self.facts, self.sign_in_file("start"), self.sign_in_file("seed")):
            remove_file(path)
        step, done = "start", False
        try:
            self.up()
            step = "ready"
            if "ready" in self.settings:
                wait_ready(next(iter(self.ports.values())), self.settings["ready"], self.seconds)
            step = "seed"
            if self.filled and "seed" in self.settings:
                self.script_step("seed")
            self.write_facts()
            done = True
        except Failed as failure:
            unhealthy_logs(self.name)
            report(step, failure)
            return 1
        finally:  # also when the job is stopped
            if not done:
                remove(self.name)
        print("test-server: ready")
        return 0

    def reset(self) -> int:
        if not self.filled:
            raise CiYamlError(f"the variant {self.variant['name']} is not filled: there is no data to bring back")
        if "seed" not in self.settings:
            raise CiYamlError("ci.yaml test_server has no seed: stop the server and start it again")
        try:
            self.script_step("seed")
        except Failed as failure:
            report("seed", failure)
            return 1
        self.write_facts()
        print("test-server: the data is back at the start")
        return 0

    def write_facts(self) -> None:
        """The one form of NS-25.9: the ports, the sign-in, the reset, the variants, then the notes."""
        lines = []
        if self.variant:
            lines.append(f"Variant {self.variant['name']}" + ("" if self.filled else " (not filled)"))
        lines += [f"{port}: localhost:{number}" for port, number in self.ports.items()]
        sign_in = [self.settings.get("sign_in", "")]
        sign_in += [read(self.sign_in_file(step), self.root) for step in ("start", "seed")]
        sign_in = "\n".join(text for text in sign_in if text)
        if sign_in:
            lines.append(f"Sign in: {sign_in}")
        if self.filled and "seed" in self.settings:
            lines.append(f"Data back to the start: {self.again}")
        if self.variants:
            lines.append("Variants: " + ", ".join(one["name"] + ("" if one["filled"] else " (not filled)")
                                                  for one in self.variants))
        if "notes" in self.settings:
            lines.append(read(self.settings["notes"], self.root))
        text = "\n".join(lines) + "\n"
        if len(text) > FACTS:
            cut = f"\n(cut after {FACTS} characters)\n"
            text = text[:FACTS - len(cut)] + cut
        with open(self.facts, "w", encoding="utf-8") as stream:
            stream.write(text)


def read(path: str, root: str) -> str:
    try:
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as stream:
            return stream.read().strip()
    except FileNotFoundError:
        return ""


def remove_file(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)


def report(step: str, failure: Failed) -> None:
    """The step last: a caller that shows only the end of the log still sees it."""
    for line in failure.last:
        print(line, file=sys.stderr)
    print(f"test-server: the step {step} failed: {failure}", file=sys.stderr, flush=True)


def _stopped(number: int, _frame: object) -> None:
    signal.signal(number, signal.SIG_IGN)  # one removal, not a second one inside it
    raise SystemExit(128 + number)


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="test_server.py")
    parser.add_argument("action", choices=("describe", "start", "reset"))
    parser.add_argument("--dir", default=".")
    args = parser.parse_args(argv)
    try:
        if args.action == "describe":
            print(json.dumps(section.description(ci_yaml.load(args.dir)["test_server"]), separators=(",", ":")))
            return 0
        server = Server(args.dir, dict(os.environ))
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(number, _stopped)
        return server.start() if args.action == "start" else server.reset()
    except CiYamlError as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
