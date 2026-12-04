import base64
import contextlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import loki_stream  # noqa: E402

URL = "http://loki.example.test"
SECRET = "s3cr3t-Value/with+chars=1234"


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.bodies = []

    def __call__(self, request, timeout=None):
        self.bodies.append(json.loads(request.data))
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome
        return FakeResponse()

    def lines(self):
        return [v[1] for b in self.bodies for s in b["streams"] for v in s["values"]]

    def stamps(self):
        return [int(v[0]) for b in self.bodies for s in b["streams"] for v in s["values"]]


def http_error(code):
    return urllib.error.HTTPError(URL, code, "x", {}, None)


class ClientTests(unittest.TestCase):
    def test_tailnet_peer_resolution_preserves_host_dns_and_uses_the_same_address_for_check_and_push(self):
        endpoint = "http://logs.tailnet.ts.net:3100"
        reply = subprocess.CompletedProcess([], 0, stdout="100.80.90.10\n")
        with mock.patch.object(loki_stream.socket, "getaddrinfo", side_effect=socket.gaierror()), \
             mock.patch.object(loki_stream.subprocess, "run", return_value=reply) as run, \
             mock.patch.object(loki_stream.socket, "create_connection") as connect:
            client = loki_stream.LokiClient(endpoint)
            self.assertEqual(client.url, "http://100.80.90.10:3100/loki/api/v1/push")
            self.assertTrue(loki_stream.reachable(endpoint))
            connect.assert_called_once_with(("100.80.90.10", 3100), timeout=8)
            self.assertEqual(run.call_args.args[0], ["tailscale", "ip", "-4", "logs.tailnet.ts.net"])
            self.assertEqual(run.call_args.kwargs["timeout"], 8)

    def test_tailnet_resolution_rejects_missing_client_wrong_address_and_timeout(self):
        for result in (FileNotFoundError(), subprocess.TimeoutExpired("tailscale", 8),
                       subprocess.CompletedProcess([], 0, stdout="192.0.2.1"),
                       subprocess.CompletedProcess([], 0, stdout="100.80.90.10\n100.80.90.11")):
            kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
            with self.subTest(result=result), \
                 mock.patch.object(loki_stream.socket, "getaddrinfo", side_effect=socket.gaierror()), \
                 mock.patch.object(loki_stream.subprocess, "run", **kwargs):
                with self.assertRaisesRegex(loki_stream.LokiError, "cannot resolve"):
                    loki_stream.LokiClient("http://logs.tailnet.ts.net")

    def test_working_dns_and_https_do_not_use_peer_address_rewriting(self):
        with mock.patch.object(loki_stream.socket, "getaddrinfo", return_value=[]), \
             mock.patch.object(loki_stream.subprocess, "run") as run:
            for url in ("http://logs.tailnet.ts.net", "https://logs.tailnet.ts.net", URL):
                self.assertEqual(loki_stream.LokiClient(url).url, url + "/loki/api/v1/push")
            run.assert_not_called()

    def client(self, outcomes):
        opener = FakeOpener(outcomes)
        sleeps = []
        return loki_stream.LokiClient(URL, opener=opener, sleep=sleeps.append), opener, sleeps

    def test_unreachable_is_retried_then_fails(self):
        client, opener, sleeps = self.client([urllib.error.URLError("down")] * 3)
        with self.assertRaisesRegex(loki_stream.LokiError, "^Loki log push failed: cannot reach"):
            client.push({"a": "b"}, [(1, "x")])
        self.assertEqual(len(opener.bodies), 3)
        self.assertEqual(len(sleeps), 2)

    def test_http_5xx_is_retried_then_fails(self):
        client, opener, _ = self.client([http_error(503)] * 3)
        with self.assertRaisesRegex(loki_stream.LokiError, "Loki log push failed: HTTP 503"):
            client.push({"a": "b"}, [(1, "x")])
        self.assertEqual(len(opener.bodies), 3)

    def test_retry_recovers(self):
        client, opener, _ = self.client([http_error(500), None])
        client.push({"a": "b"}, [(1, "x")])
        self.assertEqual(len(opener.bodies), 2)

    def test_408_and_429_are_retried(self):
        for code in (408, 429):
            client, opener, _ = self.client([http_error(code), None])
            client.push({"a": "b"}, [(1, "x")])
            self.assertEqual(len(opener.bodies), 2)

    def test_other_4xx_is_not_retried(self):
        client, opener, sleeps = self.client([http_error(400), None])
        with self.assertRaisesRegex(loki_stream.LokiError, "HTTP 400"):
            client.push({"a": "b"}, [(1, "x")])
        self.assertEqual(len(opener.bodies), 1)
        self.assertEqual(sleeps, [])

    def test_non_http_url_rejected(self):
        with self.assertRaises(loki_stream.LokiError):
            loki_stream.LokiClient("ftp://x")


LEVEL_VECTORS = [
    ("error: cannot find 'Foo' in scope", "error"), ("** BUILD FAILED **", "error"),
    ("Test Case '-[A t]' failed (0.1 seconds).", "error"), ("Traceback (most recent call last):", "error"),
    ("FATAL: out of memory", "error"), ("Executed 12 tests, with 0 failures (0 unexpected)", "info"),
    ("no errors found", "info"), ("Executed 5 tests, with 2 failures (0 unexpected)", "error"),
    ("2 errors generated.", "error"), ("Uncaught exceptions: 1", "error"), ("warning: unused variable 'x'", "warn"),
    ("WARN deprecated API", "warn"), ("Compiling Foo.swift", "info"), ("", "info"),
    ("✔ throws on a network error (1.2ms)", "info"), ("✔ a failed push leaves the offset", "info"),
    ("ℹ fail 0", "info"), ("ℹ failures 2", "error"), ("ok: connection failed", "error"),
    ("PASSWORD error", "error"), ("ok 3 - handles failure", "info"), ("PASS tests/error.test.js", "info"),
    ("+ grep -c error log.txt", "info"), ("✖ throws on a network error (1.2ms)", "error"),
    ("not ok 3 - handles failure", "error"),
    ("##[error]e: file:///A.kt:3:1 Unresolved reference", "error"), ("##[warning]WARNING: sun.misc.Unsafe", "warn"),
    ("::error file=A.swift,line=3::cannot find 'Foo' in scope", "error"), ("::warning file=A.swift,line=9::unused", "warn"),
    ("##[error]all good", "error"), ("::error::PASS tests", "error"), ("#[note] no marker", "info"),
]
STEP_VECTORS = [
    ("== xcodebuild [test-KubeCore] test", "xcodebuild [test-KubeCore] test"), ("## stage lint", "lint"),
    ("##[group]Run tests", "Run tests"), ("+ .ci/test.sh", None), ("# header", None), ("==", None),
]


class LogFormatTests(unittest.TestCase):
    """Log format v1: the vectors are the same as agent-runner/test/ci-loki-push.test.mjs (codex-skills #680)."""

    def test_level_vectors(self):
        for line, want in LEVEL_VECTORS:
            self.assertEqual(loki_stream.line_level(line), want, line)

    def test_step_vectors(self):
        for line, want in STEP_VECTORS:
            self.assertEqual(loki_stream.line_step(line), want, line)

    def test_default_address_is_the_loki_domain(self):
        self.assertEqual(loki_stream.DEFAULT_URL, "https://loki.faruqi.dev")
        self.assertIn('default: "https://loki.faruqi.dev"',
                      (Path(__file__).resolve().parents[1] / "actions" / "loki-log-stream" / "action.yml").read_text())


class StreamerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "job.log"
        self.log.write_bytes(b"")
        self.opener = FakeOpener()
        self.client = loki_stream.LokiClient(URL, opener=self.opener, sleep=lambda _: None)

    def streamer(self, environ=None, clock=lambda: 1000, **kw):
        args = {"project": "proj", "request_id": "req-1", "stage": "test"}
        args.update(kw)
        return loki_stream.LogStreamer(self.client, log_path=self.log, environ=environ or {}, clock_ns=clock, **args)

    def append(self, data):
        with self.log.open("ab") as handle:
            handle.write(data if isinstance(data, bytes) else data.encode())

    def test_labels_are_pushed(self):
        s = self.streamer()
        self.append("hello\n")
        s.step()
        self.assertEqual(self.opener.bodies[0]["streams"][0]["stream"],
                         {"project": "proj", "request_id": "req-1", "stage": "test", "source": "github",
                          "service_name": "ci"})
        self.assertEqual(self.opener.lines(), ["hello"])

    def test_os_label_comes_from_runner_os(self):
        s = self.streamer(environ={"RUNNER_OS": "macOS"})
        self.append("hello\n")
        s.step()
        self.assertEqual(self.opener.bodies[0]["streams"][0]["stream"]["os"], "macos")

    def test_lines_carry_level_and_step_metadata_and_the_text_is_unchanged(self):
        s = self.streamer()
        self.append("# header\n== xcodebuild [t] test\nCompiling A.swift\nerror: boom\n")
        s.step()
        s.finish()
        values = [v for b in self.opener.bodies for st in b["streams"] for v in st["values"]]
        self.assertEqual([(v[1], v[2]) for v in values], [
            ("# header", {"level": "info"}),
            ("== xcodebuild [t] test", {"level": "info", "step": "xcodebuild [t] test"}),
            ("Compiling A.swift", {"level": "info", "step": "xcodebuild [t] test"}),
            ("error: boom", {"level": "error", "step": "xcodebuild [t] test"}),
        ])
        self.append("warning: later\n")
        s.step()
        s.finish()
        last = [v for b in self.opener.bodies for st in b["streams"] for v in st["values"]][-1]
        self.assertEqual((last[1], last[2]), ("warning: later", {"level": "warn", "step": "xcodebuild [t] test"}))

    def test_the_scrubbed_text_is_what_is_classified_and_pushed(self):
        s = self.streamer(environ={"CI_SECRET_X": "failed-token-1234"})
        self.append("using failed-token-1234 now\n")
        s.step()
        s.finish()
        lines = self.opener.lines()
        self.assertEqual(lines, ["using [REDACTED] now"])
        meta = [v[2] for b in self.opener.bodies for st in b["streams"] for v in st["values"]]
        self.assertEqual(meta, [{"level": "info"}])

    def test_secret_split_across_steps_is_never_pushed(self):
        s = self.streamer({"CI_SECRET_TOKEN": SECRET})
        half = len(SECRET) // 2
        self.append("token=" + SECRET[:half])
        s.step()
        self.append(SECRET[half:] + "\nnext\n")
        s.step()
        s.finish()
        pushed = "\n".join(self.opener.lines())
        self.assertNotIn(SECRET, pushed)
        self.assertNotIn(SECRET[:half], pushed)
        self.assertIn("[REDACTED]", pushed)
        self.assertIn("next", pushed)

    def test_secret_forms_are_scrubbed(self):
        secret = 'pa"ss\nword/+=zz'
        forms = [secret.replace("\n", "\\n"), json.dumps(secret)[1:-1], urllib.parse.quote(secret, safe=""),
                 base64.b64encode(secret.encode()).decode(), base64.urlsafe_b64encode(secret.encode()).decode()]
        s = self.streamer({"CI_SECRET_X": secret})
        for form in forms:
            self.append(f"v={form}\n")
        self.append("raw=" + secret + "\n")
        s.step()
        s.finish()
        pushed = "\n".join(self.opener.lines())
        for form in forms + [secret]:
            self.assertNotIn(form, pushed)

    def test_partial_line_held_until_newline_or_finish(self):
        s = self.streamer()
        self.append("abc")
        s.step()
        self.assertEqual(self.opener.lines(), [])
        self.append("def\nghi")
        s.step()
        self.assertEqual(self.opener.lines(), ["abcdef"])
        s.finish()
        self.assertEqual(self.opener.lines(), ["abcdef", "ghi"])

    def replace_log(self, data):
        replacement = self.log.with_name("job.log.tmp")
        replacement.write_bytes(data)
        replacement.replace(self.log)

    def test_a_replaced_log_resumes_after_the_last_bytes_read_without_losing_or_cutting_a_line(self):
        # repository_log_capture.py compacts a log over its bound into prefix + marker + tail (ci-workflows #1289)
        s = self.streamer()
        head = "".join(f"line {i:04d} " + "x" * 60 + "\n" for i in range(30))
        self.append(head + "unfinished ")
        s.step()
        pushed = list(self.opener.lines())
        self.assertEqual(len(pushed), 30)
        self.replace_log(b"prefix\n[rollover]\n" + head.encode() + b"unfinished " + b"written during the swap\n")
        s.step()
        self.append("after\n")
        s.step()
        self.assertEqual(self.opener.lines()[30:], ["unfinished written during the swap", "after"])

    def test_a_replaced_log_without_a_match_continues_at_its_end_and_drops_the_cut_line(self):
        s = self.streamer()
        self.append("a" * 100 + "\n")
        s.step()
        self.replace_log(b"unrelated start of a cut line\nwhole one\npart")
        s.step()
        self.append("ial\nwhole two\n")
        s.step()
        self.assertEqual(self.opener.lines(), ["a" * 100, "whole two"])

    def test_a_secret_split_by_the_swap_is_never_pushed(self):
        s = self.streamer(environ={"CI_SECRET_X": SECRET})
        half = len(SECRET) // 2
        self.append("start " * 20 + SECRET[:half])
        s.step()
        self.replace_log(b"prefix\n" + ("start " * 20 + SECRET[:half] + SECRET[half:] + "\nmore\n").encode())
        s.step()
        s.finish()
        pushed = "\n".join(self.opener.lines())
        self.assertNotIn(SECRET[half:], pushed)
        self.assertNotIn(SECRET[:half], pushed)

    def test_a_log_that_shrinks_in_place_continues_at_its_end(self):
        s = self.streamer()
        self.append("one\ntwo\nthree\nfour\n")
        s.step()
        self.log.write_bytes(b"x\ny\n")
        s.step()
        self.append("five\n")
        s.step()
        self.assertEqual(self.opener.lines()[:4], ["one", "two", "three", "four"])
        self.assertEqual(self.opener.lines()[-1], "five")
        self.assertNotIn("one", self.opener.lines()[4:])

    def test_long_lines_are_split(self):
        s = self.streamer()
        self.append("a" * (loki_stream.MAX_LINE_BYTES * 2 + 5) + "\n")
        s.step()
        lines = self.opener.lines()
        self.assertEqual([len(x) for x in lines], [loki_stream.MAX_LINE_BYTES] * 2 + [5])

    def test_timestamps_strictly_increase(self):
        s = self.streamer(clock=lambda: 5)
        self.append("a\nb\nc\n")
        s.step()
        self.append("d\n")
        s.step()
        stamps = self.opener.stamps()
        self.assertEqual(len(stamps), 4)
        self.assertEqual(stamps, sorted(set(stamps)))

    def test_invalid_segments_rejected_before_any_push(self):
        for kw in ({"project": "a/b"}, {"request_id": ""}, {"stage": "x y"}, {"stage": "../x"}):
            with self.assertRaises(loki_stream.LokiError):
                self.streamer(**kw)
        self.assertEqual(self.opener.bodies, [])

    def test_push_failure_propagates_from_step(self):
        self.opener.outcomes = [http_error(400)]
        s = self.streamer()
        self.append("x\n")
        with self.assertRaises(loki_stream.LokiError):
            s.step()


class CliTests(unittest.TestCase):
    def run_main(self, argv, **patches):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = loki_stream.main(argv, {})
        return code, err.getvalue()

    def test_check_unreachable_returns_1_with_loki_message(self):
        with mock.patch.object(loki_stream, "reachable", return_value=False):
            code, err = self.run_main(["check", "--loki-url", URL])
        self.assertEqual(code, 1)
        self.assertIn("Loki log push failed", err)

    def test_check_reachable_returns_0(self):
        with mock.patch.object(loki_stream, "reachable", return_value=True):
            code, _ = self.run_main(["check", "--loki-url", URL])
        self.assertEqual(code, 0)

    def test_probe_command_is_gone(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            loki_stream.main(["probe", "--loki-url", URL], {})

    def test_stream_failure_returns_1_and_prints_loki_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "job.log"
            log.write_text("line\n")
            stop = Path(tmp) / "stop"
            stop.write_text("")
            opener = FakeOpener([urllib.error.URLError("down")] * 3)
            real = loki_stream.LokiClient

            def make(url):
                return real(url, opener=opener, sleep=lambda _: None)

            with mock.patch.object(loki_stream, "LokiClient", make):
                code, err = self.run_main(["stream", "--loki-url", URL, "--repository", "o/proj",
                                           "--request-id", "r1", "--stage", "test", "--log-path", str(log),
                                           "--stop-file", str(stop), "--interval", "0.01"])
        self.assertEqual(code, 1)
        self.assertIn("Loki log push failed", err)

    def test_stream_invalid_stage_returns_1_before_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, err = self.run_main(["stream", "--loki-url", URL, "--repository", "o/proj",
                                       "--request-id", "r1", "--stage", "a b", "--log-path", f"{tmp}/l",
                                       "--stop-file", f"{tmp}/s"])
        self.assertEqual(code, 1)
        self.assertIn("Loki log push failed", err)

    def test_secrets_come_from_stdin_and_are_scrubbed(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "job.log"
            log.write_text("before " + SECRET + " after\n")
            stop = Path(tmp) / "stop"
            stop.write_text("")
            opener = FakeOpener()
            client = loki_stream.LokiClient(URL, opener=opener, sleep=lambda _: None)
            with mock.patch.object(loki_stream, "LokiClient", lambda url: client), \
                 mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"CI_SECRET_A": SECRET, "OTHER": "ignored"}))):
                code = loki_stream.main(["stream", "--loki-url", URL, "--repository", "o/p", "--request-id", "r", "--stage", "lint",
                                         "--log-path", str(log), "--stop-file", str(stop), "--interval", "0.01", "--secrets-stdin"], {})
        self.assertEqual(code, 0)
        self.assertEqual(opener.lines(), ["before [REDACTED] after"])


if __name__ == "__main__":
    unittest.main()
