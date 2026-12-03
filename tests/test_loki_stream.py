import base64
import contextlib
import io
import json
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
                         {"project": "proj", "request_id": "req-1", "stage": "test", "source": "github"})
        self.assertEqual(self.opener.lines(), ["hello"])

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


if __name__ == "__main__":
    unittest.main()
