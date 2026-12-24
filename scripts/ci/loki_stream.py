#!/usr/bin/env python3
"""Ship a growing stage log to Loki with stock Grafana Alloy (standard library only).

Central CI jobs push their log lines straight to Loki over the private network while the stage runs (owner
decisions, 2 and 4 Dec 2026: no log object goes to S3; nothing is hand-built that an open-source shipper does).
The tailing, batching, retrying and pushing is Grafana Alloy (loki.source.file, loki.process, loki.write); this file
only supervises it: it fetches the pinned Alloy release (sha256 checked), writes its configuration (the labels
project, request_id, stage, source=github, service_name=ci and os, and one stage.replace that redacts the job's
CI_SECRET_* values, also as \\n-escaped, JSON-escaped, URL-quoted and base64), starts it, and at the stop file
waits until Alloy has sent every line it read before it ends it. The level of a line is not computed anywhere: the
repository writes `[ERROR]`, `[WARNING]`, logfmt or JSON and Loki's own detection reads it (`detected_level`).

The configuration holds the secret values, so it is written 0600 and deleted as soon as Alloy is ready; Alloy runs
with a minimal environment. A push that Loki refuses or drops fails the job: every error names Loki and the cause,
and the process exits 1.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_lines import escape  # noqa: E402

try:
    import fcntl
except ImportError:  # not on Windows; the lock is then skipped
    fcntl = None

DEFAULT_URL = "https://loki.faruqi.dev"
PUSH_PATH = "/loki/api/v1/push"
ALLOY_VERSION = "v1.22.0"
ALLOY_SHA256 = {  # alloy-<os>-<arch>.zip (Windows: .exe.zip) of the release's SHA256SUMS
    ("darwin", "amd64"): "6816ce05d140ff7ff1f96dfb1c2b7fa2078d9c916fc925ffb8137f393d7c138e",
    ("darwin", "arm64"): "f7d758226b3c6d3dc05623c2f805ae1c7910b8caa5ab6790c9234d663161b071",
    ("linux", "amd64"): "62d177feb18c9b6ffd636c8273aa82a6afc75a507d096ff951749df23c3176f9",
    ("linux", "arm64"): "cc2c4d7bc25d3ef7df8c95395759879ba4eb0d016db068c07dcb7aa88f436ad3",
    ("windows", "amd64"): "ba0303f8aaa8f7b457015e1454aff509a18358ebe0b583b3b276c5652ca679a7",
}
ALLOY_URL = "https://github.com/grafana/alloy/releases/download/{version}/{name}.zip"
READY_TIMEOUT_SECONDS = 30
FLUSH_TIMEOUT_SECONDS = 60
BATCH_WAIT = "1s"
CHECK_ATTEMPTS = 4
CHECK_PAUSE_SECONDS = 3
MIN_VARIANT_BYTES = 6
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
SERVICE_NAME = "ci"


class LokiError(RuntimeError):
    def __init__(self, cause: str) -> None:
        super().__init__(f"Loki log push failed: {cause}")


def scrub_values(environ: Mapping[str, str]) -> list[bytes]:
    """Every form of every CI_SECRET_* value a log line must never carry, longest first."""
    values: list[bytes] = []
    for name, value in environ.items():
        if not value or not name.startswith("CI_SECRET_"):
            continue
        raw = value.encode()
        # escape: as a report line writes it (report_lines.py)
        candidates = [raw, raw.replace(b"\n", b"\\n"), escape(value).encode(), json.dumps(value)[1:-1].encode(),
                      urllib.parse.quote(value, safe="").encode(), base64.b64encode(raw), base64.urlsafe_b64encode(raw)]
        for line in value.splitlines():
            if len(line.strip().encode()) >= MIN_VARIANT_BYTES:
                candidates += [line.strip().encode(), escape(line.strip()).encode()]
        for candidate in candidates:
            if candidate and (candidate == raw or len(candidate) >= MIN_VARIANT_BYTES) and candidate not in values:
                values.append(candidate)
    return sorted(values, key=len, reverse=True)


def go_quote(text: str) -> str:
    """The text as a literal in a Go (RE2) regular expression."""
    return re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", text)


def scrub_expression(values: list[bytes]) -> str | None:
    """One capture group matching any secret form, for Alloy's stage.replace; None when there is no secret."""
    texts: list[str] = []
    for value in values:
        try:
            text = value.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text and text not in texts:
            texts.append(text)
    if not texts:
        return None
    return "(" + "|".join(go_quote(text) for text in sorted(texts, key=len, reverse=True)) + ")"


def alloy_string(text: str) -> str:
    return json.dumps(text)


def push_url(base: str) -> str:
    base = base.rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LokiError(f"loki_url {base!r} is not an http(s) URL")
    return base + PUSH_PATH


def build_config(*, loki_url: str, log_path: str, labels: Mapping[str, str], expression: str | None,
                 report_path: str = "") -> str:
    targets = [{"__path__": log_path, **labels}]
    if report_path:
        targets.append({"__path__": report_path, **labels, "step": "report"})  # NS-37.6: only this stream has `step`
    paths = ", ".join("{" + ", ".join(f"{alloy_string(k)} = {alloy_string(v)}" for k, v in t.items()) + "}" for t in targets)
    scrub = ""
    forward = "loki.write.loki.receiver"
    if expression is not None:
        scrub = (f'loki.process "scrub" {{\n  stage.replace {{\n    expression = {alloy_string(expression)}\n'
                 f'    replace    = "[REDACTED]"\n  }}\n  forward_to = [loki.write.loki.receiver]\n}}\n')
        forward = "loki.process.scrub.receiver"
    return (f'local.file_match "job" {{\n  path_targets = [{paths}]\n  sync_period = "1s"\n}}\n'
            f'loki.source.file "job" {{\n  targets    = local.file_match.job.targets\n  forward_to = [{forward}]\n}}\n'
            f'{scrub}'
            f'loki.write "loki" {{\n  endpoint {{\n    url        = {alloy_string(push_url(loki_url))}\n'
            f'    batch_wait = "{BATCH_WAIT}"\n  }}\n}}\n')


def platform_key(system: str | None = None, machine: str | None = None) -> tuple[str, str]:
    system = (system or sys.platform).lower()
    machine = (machine or platform.machine()).lower()
    os_name = "darwin" if system.startswith("darwin") else "linux" if system.startswith("linux") else "windows" if system.startswith("win") else system
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine)
    if (os_name, arch) not in ALLOY_SHA256:
        raise LokiError(f"no pinned Alloy release for {os_name}/{arch}")
    return os_name, arch


def cache_root(environ: Mapping[str, str]) -> Path:
    """Where the Alloy release is kept between jobs: LOKI_ALLOY_DIR (the action sets it to a cached folder on hosted runners),
    else a per-user folder that survives reboots on a machine that runs many jobs (~/.cache/loki-alloy)."""
    given = environ.get("LOKI_ALLOY_DIR")
    if given:
        return Path(given)
    home = environ.get("HOME") or os.path.expanduser("~")
    return Path(home) / ".cache" / "loki-alloy"


def ensure_binary(environ: Mapping[str, str]) -> str:
    """The Alloy executable: LOKI_ALLOY_BIN when set, else the pinned release, downloaded once and checked."""
    given = environ.get("LOKI_ALLOY_BIN")
    if given:
        return given
    os_name, arch = platform_key()
    base = cache_root(environ) / f"alloy-{ALLOY_VERSION}-{os_name}-{arch}"
    binary = base / f"alloy-{os_name}-{arch}{'.exe' if os_name == 'windows' else ''}"
    if binary.is_file() and os.access(binary, os.X_OK):
        return str(binary)
    base.mkdir(parents=True, exist_ok=True)
    # Several streams of one job (the stage workflows start one per stage) install at the same moment on a cold cache:
    # one holds the lock and downloads, the others wait and then find the binary. Each writes under its own temp names.
    with open(base / ".install.lock", "w") as lock:
        if fcntl is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        if binary.is_file() and os.access(binary, os.X_OK):
            return str(binary)
        archive = base / f"alloy.{os.getpid()}.zip"
        url = ALLOY_URL.format(version=ALLOY_VERSION, name=binary.name)
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(url, timeout=60) as response, archive.open("wb") as output:
                for chunk in iter(lambda: response.read(1 << 20), b""):
                    digest.update(chunk)
                    output.write(chunk)
        except (OSError, urllib.error.URLError) as exc:
            archive.unlink(missing_ok=True)
            raise LokiError(f"cannot download Alloy {ALLOY_VERSION} ({getattr(exc, 'reason', exc)})") from None
        if digest.hexdigest() != ALLOY_SHA256[(os_name, arch)]:
            archive.unlink(missing_ok=True)
            raise LokiError(f"the Alloy {ALLOY_VERSION} download does not match its pinned sha256")
        staging = base / f".extract.{os.getpid()}"
        try:
            with zipfile.ZipFile(archive) as bundle:
                bundle.extract(binary.name, staging)
            (staging / binary.name).chmod(0o755)
            try:
                os.replace(staging / binary.name, binary)  # the binary appears complete or not at all
            except PermissionError:  # Windows has no lock above and cannot replace a program another stream already runs
                if not binary.is_file():
                    raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            archive.unlink(missing_ok=True)
    return str(binary)


def metric_sum(text: str, name: str, *, reason_free: bool = True) -> float:
    total = 0.0
    for line in text.splitlines():
        if line.startswith(name + "{") or line.startswith(name + " "):
            try:
                total += float(line.rsplit(" ", 1)[1])
            except (IndexError, ValueError):
                pass
    return total


def flush_state(metrics: str) -> dict[str, float]:
    return {
        "read_lines": metric_sum(metrics, "loki_source_file_read_lines_total"),
        "sent": metric_sum(metrics, "loki_write_sent_entries_total"),
        "dropped": metric_sum(metrics, "loki_write_dropped_entries_total"),
    }


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def http_text(url: str, timeout: float = 5) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def count_lines(log_path: Path | None) -> int:
    """The non-empty lines the log holds now: what Alloy must have read and sent before it is ended."""
    if log_path is None:
        return 0
    try:
        return sum(1 for line in log_path.read_bytes().split(b"\n") if line.rstrip(b"\r"))
    except OSError:
        return 0


def supervise(*, binary: str, config: str, stop_file: Path, log_path: Path | None = None,
              report_path: Path | None = None, port: int | None = None,
              ready_timeout: float = READY_TIMEOUT_SECONDS, flush_timeout: float = FLUSH_TIMEOUT_SECONDS,
              poll: float = 0.5) -> int:
    port = port or free_port()
    work = Path(tempfile.mkdtemp(prefix="loki-alloy-"))
    os.chmod(work, 0o700)
    config_path = work / "config.alloy"
    config_path.write_text(config, encoding="utf-8")
    config_path.chmod(0o600)
    env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "SYSTEMROOT", "TEMP", "TMP") if key in os.environ}
    log = (work / "alloy.out").open("wb")
    process = subprocess.Popen([binary, "run", f"--storage.path={work}/data", f"--server.http.listen-addr=127.0.0.1:{port}",
                                "--disable-reporting", str(config_path)], stdout=log, stderr=subprocess.STDOUT, env=env)
    base = f"http://127.0.0.1:{port}"
    stopping = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stopping.update(now=True))
    signal.signal(signal.SIGINT, lambda *_: stopping.update(now=True))

    def tail() -> str:
        try:
            return (work / "alloy.out").read_bytes()[-400:].decode("utf-8", "replace").strip().replace("\n", " | ")
        except OSError:
            return ""

    def finish(code: int, message: str = "") -> int:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        log.close()
        if message:
            print(LokiError(message), file=sys.stderr)
        shutil.rmtree(work, ignore_errors=True)
        return code

    deadline = time.monotonic() + ready_timeout
    while True:
        if process.poll() is not None:
            return finish(1, f"Alloy exited at start ({tail()})")
        try:
            if "ready" in http_text(base + "/-/ready", 2).lower():
                break
        except (OSError, urllib.error.URLError):
            pass
        if time.monotonic() > deadline:
            return finish(1, f"Alloy was not ready within {int(ready_timeout)} s ({tail()})")
        time.sleep(0.2)
    config_path.unlink(missing_ok=True)  # the secret values are in memory only from here on

    while not stop_file.exists() and not stopping["now"]:
        if process.poll() is not None:
            return finish(1, f"Alloy stopped while the job ran ({tail()})")
        time.sleep(poll)

    # everything Alloy read must be sent before it is ended: it has read every line the log holds and sent every line it read
    expected = count_lines(log_path) + count_lines(report_path)
    deadline = time.monotonic() + flush_timeout
    last = None
    stable = 0
    while True:
        try:
            state = flush_state(http_text(base + "/metrics"))
        except (OSError, urllib.error.URLError):
            return finish(1, f"Alloy stopped before its last lines were sent ({tail()})")
        if state["dropped"] > 0:
            return finish(1, f"Alloy dropped {int(state['dropped'])} log line(s) ({tail()})")
        done = state["read_lines"] >= expected and state["sent"] >= state["read_lines"]
        stable = stable + 1 if done and state == last else 0
        last = state
        if stable >= 3:
            return finish(0)
        if time.monotonic() > deadline:
            return finish(1, f"Loki did not take every line within {int(flush_timeout)} s "
                             f"(read {int(state['read_lines'])}, sent {int(state['sent'])}; {tail()})")
        time.sleep(max(poll, 0.5))


def reachable(base_url: str, timeout: float = 8) -> str:
    """Empty when a TCP connection to Loki opens, else why it did not."""
    try:
        parsed = urllib.parse.urlsplit(base_url)
        if not parsed.hostname:
            return "no host name"
        with socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)),
                                      timeout=timeout):
            return ""
    except (OSError, ValueError) as exc:
        return str(exc) or type(exc).__name__


def wait_reachable(base_url: str, attempts: int) -> str:
    """Loki as `reachable`, tried again after a pause: a joined private network does not prove its route is ready yet
    (actions/private-git probes git.faruqi.dev the same way)."""
    for attempt in range(1, attempts + 1):
        error = reachable(base_url)
        if not error or attempt == attempts:
            break
        print(f"Loki not reachable yet (attempt {attempt}/{attempts}): {error}", file=sys.stderr)
        time.sleep(CHECK_PAUSE_SECONDS)
    return error


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version")  # the pinned Alloy version: the key of the action's cache
    for name in ("check", "stream"):
        command = sub.add_parser(name)
        command.add_argument("--loki-url", default=DEFAULT_URL)
        if name == "check":
            command.add_argument("--attempts", type=int, default=CHECK_ATTEMPTS)
        if name == "stream":
            command.add_argument("--repository", required=True)
            command.add_argument("--request-id", required=True)
            command.add_argument("--stage", required=True)
            command.add_argument("--log-path", required=True)
            command.add_argument("--report-path", default="", help="the step's report lines, sent with step=report")
            command.add_argument("--stop-file", required=True)
            command.add_argument("--interval", type=float, default=2, help="ignored (Alloy batches every second)")
            command.add_argument("--source", default="github", help="the source label: github (Central CI) or local (the agent runner's own jobs)")
            command.add_argument("--machine", default="", help="the machine label of a local job (replaces the os label)")
            command.add_argument("--secrets-stdin", action="store_true",
                                 help="read the CI_SECRET_* values as one JSON object from stdin, so they are not in this process's environment")
    args = parser.parse_args(argv)
    if args.command == "version":
        print(ALLOY_VERSION)
        return 0
    try:
        push_url(args.loki_url)
    except LokiError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.command == "check":
        error = wait_reachable(args.loki_url, max(args.attempts, 1))
        if error:
            print(f"Loki log push failed: {args.loki_url} is not reachable from this job "
                  f"(private network not joined or Loki down): {error}", file=sys.stderr)
            return 1
        return 0
    if args.secrets_stdin:
        try:
            given = json.loads(sys.stdin.read())
            environ = {**environ, **{k: v for k, v in given.items() if k.startswith("CI_SECRET_") and isinstance(v, str)}}
        except (ValueError, AttributeError):
            print("Loki log push failed: the secret values on stdin are not a JSON object", file=sys.stderr)
            return 1
    project = args.repository.rsplit("/", 1)[-1]
    for value in (project, args.request_id, args.stage):
        if not SEGMENT.match(value):
            print(LokiError("project, request_id and stage must each be one bounded segment"), file=sys.stderr)
            return 1
    if not SEGMENT.match(args.source) or (args.machine and not SEGMENT.match(args.machine)):
        print(LokiError("source and machine must each be one bounded segment"), file=sys.stderr)
        return 1
    labels = {"project": project, "request_id": args.request_id, "stage": args.stage, "source": args.source, "service_name": SERVICE_NAME}
    if args.machine:
        labels["machine"] = args.machine
    else:
        runner_os = str(environ.get("RUNNER_OS", "")).lower()
        if SEGMENT.match(runner_os):
            labels["os"] = runner_os
    try:
        binary = ensure_binary(environ)
        report_path = Path(args.report_path).absolute() if args.report_path else None
        config = build_config(loki_url=args.loki_url, log_path=str(Path(args.log_path).absolute()), labels=labels,
                              expression=scrub_expression(scrub_values(environ)),
                              report_path=str(report_path or ""))
    except LokiError as exc:
        print(exc, file=sys.stderr)
        return 1
    return supervise(binary=binary, config=config, stop_file=Path(args.stop_file), log_path=Path(args.log_path),
                     report_path=report_path)


if __name__ == "__main__":
    raise SystemExit(main())
