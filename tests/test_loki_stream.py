"""loki_stream.py: the supervisor of stock Grafana Alloy that ships a job log to Loki (ci-workflows #1289)."""
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import loki_stream  # noqa: E402
import report_lines  # noqa: E402

URL = "https://loki.example.test"
SECRET = "s3cr3t-Value/with+chars=1234"

FAKE_ALLOY = textwrap.dedent('''\
    #!/usr/bin/env python3
    import http.server, re, sys
    addr = [a for a in sys.argv if a.startswith("--server.http.listen-addr=")][0].split("=", 1)[1]
    host, port = addr.split(":")
    mode = re.search(r"mode=(\\w+)", open(sys.argv[-1]).read()).group(1)
    if mode == "exit":
        print("config error: boom")
        sys.exit(3)
    metrics = {
        "ok": "loki_source_file_read_lines_total{path=\\"x\\"} 3\\nloki_write_sent_entries_total{host=\\"h\\"} 3\\n"
              "loki_write_dropped_entries_total{reason=\\"rate_limited\\"} 0\\n",
        "dropped": "loki_source_file_read_lines_total{path=\\"x\\"} 3\\nloki_write_sent_entries_total{host=\\"h\\"} 1\\n"
                   "loki_write_dropped_entries_total{reason=\\"rate_limited\\"} 2\\n",
        "stuck": "loki_source_file_read_lines_total{path=\\"x\\"} 3\\nloki_write_sent_entries_total{host=\\"h\\"} 1\\n"
                 "loki_write_dropped_entries_total{reason=\\"rate_limited\\"} 0\\n",
        "unread": "loki_source_file_read_lines_total{path=\\"x\\"} 1\\nloki_write_sent_entries_total{host=\\"h\\"} 1\\n"
                  "loki_write_dropped_entries_total{reason=\\"rate_limited\\"} 0\\n",
    }[mode]
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = ("Alloy is ready.\\n" if self.path == "/-/ready" else metrics).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    http.server.HTTPServer((host, int(port)), H).serve_forever()
''')


class SecretTests(unittest.TestCase):
    def test_secret_forms_are_collected_longest_first(self):
        values = loki_stream.scrub_values({"CI_SECRET_A": SECRET, "OTHER": "ignored", "CI_SECRET_EMPTY": ""})
        self.assertIn(SECRET.encode(), values)
        self.assertIn(loki_stream.base64.b64encode(SECRET.encode()), values)
        self.assertIn(loki_stream.urllib.parse.quote(SECRET, safe="").encode(), values)
        self.assertNotIn(b"ignored", values)
        self.assertEqual(values, sorted(values, key=len, reverse=True))

    def test_the_expression_matches_every_form_and_nothing_else(self):
        expression = loki_stream.scrub_expression(loki_stream.scrub_values({"CI_SECRET_A": SECRET}))
        pattern = re.compile(expression)
        for form in (SECRET, loki_stream.base64.b64encode(SECRET.encode()).decode(), "s3cr3t-Value%2Fwith%2Bchars%3D1234"):
            self.assertEqual(pattern.sub("[REDACTED]", f"token {form} end"), "token [REDACTED] end")
        self.assertEqual(pattern.sub("[REDACTED]", "plain line"), "plain line")
        self.assertIsNone(loki_stream.scrub_expression([]))

    def test_regex_metacharacters_in_a_secret_are_literal(self):
        expression = loki_stream.scrub_expression(loki_stream.scrub_values({"CI_SECRET_A": "a.b*c(d)|e[f]{g}^$+?\\h"}))
        self.assertEqual(re.sub(expression, "X", "k a.b*c(d)|e[f]{g}^$+?\\h k"), "k X k")
        self.assertEqual(re.sub(expression, "X", "k aXb*c(d)|e[f]{g}^$+?\\h k"), "k aXb*c(d)|e[f]{g}^$+?\\h k")


class ConfigTests(unittest.TestCase):
    def config(self, expression="(abc)"):
        return loki_stream.build_config(loki_url=URL, log_path="/tmp/job.log", expression=expression,
                                        labels={"project": "p", "request_id": "r1", "stage": "lint", "source": "github", "service_name": "ci", "os": "linux"})

    def test_labels_path_url_and_redaction_are_in_the_config(self):
        text = self.config()
        self.assertIn('"__path__" = "/tmp/job.log"', text)
        for pair in ('"project" = "p"', '"request_id" = "r1"', '"stage" = "lint"', '"source" = "github"', '"service_name" = "ci"', '"os" = "linux"'):
            self.assertIn(pair, text)
        self.assertIn(f'url        = "{URL}/loki/api/v1/push"', text)
        self.assertIn('expression = "(abc)"', text)
        self.assertIn("forward_to = [loki.process.scrub.receiver]", text)

    def test_without_a_secret_there_is_no_redaction_stage(self):
        text = self.config(expression=None)
        self.assertNotIn("loki.process", text)
        self.assertIn("forward_to = [loki.write.loki.receiver]", text)

    def test_the_level_is_not_computed_anywhere(self):
        text = self.config()
        self.assertNotIn("level", text.replace("detected_level", ""))
        self.assertNotIn("structured_metadata", text)

    def test_only_http_urls_are_accepted(self):
        with self.assertRaises(loki_stream.LokiError):
            loki_stream.push_url("ftp://loki")

    def test_default_address_is_the_loki_domain(self):
        self.assertEqual(loki_stream.DEFAULT_URL, "https://loki.faruqi.dev")
        self.assertIn('default: "https://loki.faruqi.dev"',
                      (Path(__file__).resolve().parents[1] / "actions" / "loki-log-stream" / "action.yml").read_text())


class ReportStreamTests(unittest.TestCase):
    def test_the_report_file_is_a_second_target_and_only_it_has_step(self):
        config = loki_stream.build_config(loki_url=URL, log_path="/tmp/job.log", expression=None, report_path="/tmp/report.log",
                                          labels={"request_id": "r"})
        targets = config.split("path_targets = [", 1)[1].split("]\n", 1)[0].split("}, {")
        self.assertEqual(len(targets), 2)
        self.assertNotIn("step", targets[0])
        self.assertIn('"__path__" = "/tmp/report.log"', targets[1])
        self.assertIn('"step" = "report"', targets[1])
        alone = loki_stream.build_config(loki_url=URL, log_path="/tmp/job.log", expression=None, labels={})
        self.assertNotIn("step", alone)

    def test_a_secret_is_found_as_a_report_line_writes_it(self):
        for secret in ('pa"ss\\word-é', 'line "one"\nsecond\ttab'):
            expression = loki_stream.scrub_expression(loki_stream.scrub_values({"CI_SECRET_A": secret}))
            line = report_lines.line_of(report_lines.finding("error", f"it is {secret} here"))
            self.assertEqual(re.sub(expression, "[REDACTED]", line), 'level=error msg="it is [REDACTED] here"')


class BinaryTests(unittest.TestCase):
    def test_platform_keys(self):
        self.assertEqual(loki_stream.platform_key("linux", "x86_64"), ("linux", "amd64"))
        self.assertEqual(loki_stream.platform_key("linux", "aarch64"), ("linux", "arm64"))
        self.assertEqual(loki_stream.platform_key("darwin", "arm64"), ("darwin", "arm64"))
        self.assertEqual(loki_stream.platform_key("win32", "AMD64"), ("windows", "amd64"))
        with self.assertRaises(loki_stream.LokiError):
            loki_stream.platform_key("freebsd14", "x86_64")

    def test_windows_downloads_and_unpacks_the_exe(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr("alloy-windows-amd64.exe", "MZ")
        body, urls = buffer.getvalue(), []
        def opener(url, **_):
            urls.append(url)
            return contextlib.closing(io.BytesIO(body))
        real = os.replace
        def replace(source, target):  # another stream was first and already runs its copy
            real(source, target)
            raise PermissionError("in use")
        with tempfile.TemporaryDirectory() as cache, \
             mock.patch.object(loki_stream, "platform_key", return_value=("windows", "amd64")), \
             mock.patch.dict(loki_stream.ALLOY_SHA256, {("windows", "amd64"): hashlib.sha256(body).hexdigest()}), \
             mock.patch.object(loki_stream.urllib.request, "urlopen", side_effect=opener), \
             mock.patch.object(loki_stream.os, "replace", side_effect=replace):
            path = loki_stream.ensure_binary({"LOKI_ALLOY_DIR": cache})
            self.assertTrue(Path(path).is_file())
        self.assertTrue(path.endswith("alloy-windows-amd64.exe"))
        self.assertTrue(urls[0].endswith("/alloy-windows-amd64.exe.zip"), urls)

    def test_every_pinned_checksum_is_a_sha256(self):
        for key, digest in loki_stream.ALLOY_SHA256.items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$", key)

    def test_the_release_is_kept_where_it_is_reused(self):
        self.assertEqual(loki_stream.cache_root({"LOKI_ALLOY_DIR": "/cache/alloy", "HOME": "/h"}), Path("/cache/alloy"))
        self.assertEqual(loki_stream.cache_root({"HOME": "/h"}), Path("/h/.cache/loki-alloy"))

    def test_a_cached_release_is_used_without_any_download(self):
        with tempfile.TemporaryDirectory() as cache, \
             mock.patch.object(loki_stream, "platform_key", return_value=("linux", "amd64")), \
             mock.patch.object(loki_stream.urllib.request, "urlopen", side_effect=AssertionError("no download")):
            folder = Path(cache) / f"alloy-{loki_stream.ALLOY_VERSION}-linux-amd64"
            folder.mkdir()
            binary = folder / "alloy-linux-amd64"
            binary.write_text("#!/bin/sh\n")
            binary.chmod(0o755)
            self.assertEqual(loki_stream.ensure_binary({"LOKI_ALLOY_DIR": cache}), str(binary))

    def test_the_version_command_prints_the_pin(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(loki_stream.main(["version"], {}), 0)
        self.assertEqual(out.getvalue().strip(), loki_stream.ALLOY_VERSION)

    def test_an_explicit_binary_wins(self):
        self.assertEqual(loki_stream.ensure_binary({"LOKI_ALLOY_BIN": "/opt/alloy"}), "/opt/alloy")

    def archive(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            bundle.writestr("alloy-linux-amd64", "#!/bin/sh\n")
        return buffer.getvalue()

    def fetch(self, body, expected):
        with tempfile.TemporaryDirectory() as cache, \
             mock.patch.object(loki_stream, "platform_key", return_value=("linux", "amd64")), \
             mock.patch.dict(loki_stream.ALLOY_SHA256, {("linux", "amd64"): expected}), \
             mock.patch.object(loki_stream.urllib.request, "urlopen", side_effect=lambda *a, **k: contextlib.closing(io.BytesIO(body))):
            return loki_stream.ensure_binary({"LOKI_ALLOY_DIR": cache}), cache

    def test_a_download_with_the_pinned_checksum_is_unpacked_and_executable(self):
        body = self.archive()
        path, _ = self.fetch(body, hashlib.sha256(body).hexdigest())
        self.assertTrue(path.endswith("alloy-linux-amd64"))

    def test_concurrent_installs_share_one_download_and_one_complete_binary(self):
        import threading
        body = self.archive()
        calls = []
        def opener(*a, **k):
            calls.append(1)
            return contextlib.closing(io.BytesIO(body))
        results = []
        with tempfile.TemporaryDirectory() as cache, \
             mock.patch.object(loki_stream, "platform_key", return_value=("linux", "amd64")), \
             mock.patch.dict(loki_stream.ALLOY_SHA256, {("linux", "amd64"): hashlib.sha256(body).hexdigest()}), \
             mock.patch.object(loki_stream.urllib.request, "urlopen", side_effect=opener):
            def install():
                results.append(loki_stream.ensure_binary({"LOKI_ALLOY_DIR": cache}))
            threads = [threading.Thread(target=install) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(len(results), 6)
        self.assertEqual(len(calls), 1, "one download for every stream of the job")

    def test_a_download_that_does_not_match_the_checksum_is_refused(self):
        with self.assertRaises(loki_stream.LokiError) as caught:
            self.fetch(self.archive(), "0" * 64)
        self.assertIn("sha256", str(caught.exception))


class MetricsTests(unittest.TestCase):
    def test_flush_state_sums_every_series(self):
        text = ('loki_source_file_read_lines_total{path="a"} 2\nloki_source_file_read_lines_total{path="b"} 3\n'
                'loki_write_sent_entries_total{host="h"} 5\nloki_write_dropped_entries_total{reason="x"} 0\n'
                'loki_write_dropped_entries_total{reason="y"} 1\nother_total 9\n')
        self.assertEqual(loki_stream.flush_state(text), {"read_lines": 5.0, "sent": 5.0, "dropped": 1.0})


class SuperviseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.binary = self.root / "alloy"
        self.binary.write_text(FAKE_ALLOY)
        self.binary.chmod(self.binary.stat().st_mode | stat.S_IEXEC)
        self.log = self.root / "job.log"
        self.log.write_text("one\ntwo\n\nthree\n")
        self.stop = self.root / "stop"
        self.stop.write_text("")

    def run_mode(self, mode, **kw):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = loki_stream.supervise(binary=str(self.binary), config=f"# mode={mode}\n", stop_file=self.stop,
                                         log_path=self.log, ready_timeout=15, poll=0.05, **kw)
        return code, errors.getvalue()

    def test_every_line_read_and_sent_ends_cleanly(self):
        code, errors = self.run_mode("ok", flush_timeout=15)
        self.assertEqual((code, errors), (0, ""))

    def test_dropped_lines_fail_the_job_naming_loki(self):
        code, errors = self.run_mode("dropped", flush_timeout=15)
        self.assertEqual(code, 1)
        self.assertIn("Loki log push failed: Alloy dropped 2 log line(s)", errors)

    def test_lines_that_are_never_sent_fail_after_the_flush_timeout(self):
        code, errors = self.run_mode("stuck", flush_timeout=2)
        self.assertEqual(code, 1)
        self.assertIn("Loki did not take every line within 2 s (read 3, sent 1", errors)

    def test_lines_alloy_never_read_fail_too(self):
        code, errors = self.run_mode("unread", flush_timeout=2)
        self.assertEqual(code, 1)
        self.assertIn("read 1, sent 1", errors)

    def test_alloy_that_exits_at_start_fails_with_its_output(self):
        code, errors = self.run_mode("exit")
        self.assertEqual(code, 1)
        self.assertIn("Alloy exited at start", errors)
        self.assertIn("config error: boom", errors)

    def test_the_configuration_with_the_secrets_is_gone_after_the_run(self):
        made = []
        real = tempfile.mkdtemp
        with mock.patch.object(loki_stream.tempfile, "mkdtemp", side_effect=lambda **k: made.append(real(**k)) or made[-1]):
            self.run_mode("ok", flush_timeout=15)
        self.assertEqual(len(made), 1)
        self.assertFalse(Path(made[0]).exists(), "the work folder with config.alloy is removed")

    def test_line_count_ignores_empty_lines(self):
        self.assertEqual(loki_stream.count_lines(self.log), 3)
        self.assertEqual(loki_stream.count_lines(self.root / "missing.log"), 0)


class CliTests(unittest.TestCase):
    def run_main(self, argv, environ=None, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = loki_stream.main(argv, environ if environ is not None else {})
        return code, err.getvalue()

    def test_check_unreachable_returns_1_with_a_loki_message_after_every_attempt(self):
        with mock.patch.object(loki_stream, "reachable", return_value="timed out") as reachable, \
                mock.patch.object(loki_stream.time, "sleep") as sleep:
            code, err = self.run_main(["check", "--loki-url", URL])
        self.assertEqual(code, 1)
        self.assertIn("Loki log push failed", err)
        self.assertIn("timed out", err)
        self.assertEqual(reachable.call_count, loki_stream.CHECK_ATTEMPTS)
        self.assertEqual(sleep.call_count, loki_stream.CHECK_ATTEMPTS - 1)

    def test_check_reachable_returns_0(self):
        with mock.patch.object(loki_stream, "reachable", return_value=""):
            self.assertEqual(self.run_main(["check", "--loki-url", URL])[0], 0)

    def test_check_passes_when_the_route_comes_up_on_a_later_attempt(self):
        with mock.patch.object(loki_stream, "reachable", side_effect=["timed out", "timed out", ""]) as reachable, \
                mock.patch.object(loki_stream.time, "sleep"):
            self.assertEqual(self.run_main(["check", "--loki-url", URL])[0], 0)
        self.assertEqual(reachable.call_count, 3)

    def test_one_attempt_does_not_wait(self):
        with mock.patch.object(loki_stream, "reachable", return_value="timed out"), \
                mock.patch.object(loki_stream.time, "sleep") as sleep:
            self.assertEqual(self.run_main(["check", "--attempts", "1", "--loki-url", URL])[0], 1)
        sleep.assert_not_called()

    def test_an_invalid_stage_is_refused_before_anything_starts(self):
        with mock.patch.object(loki_stream, "supervise") as supervise:
            code, err = self.run_main(["stream", "--repository", "o/p", "--request-id", "r", "--stage", "bad stage",
                                       "--log-path", "/tmp/x", "--stop-file", "/tmp/y"])
        self.assertEqual(code, 1)
        self.assertIn("one bounded segment", err)
        supervise.assert_not_called()

    def test_secrets_come_from_stdin_into_the_redaction_and_not_the_environment(self):
        with mock.patch.object(loki_stream, "supervise", return_value=0) as supervise, \
             mock.patch.object(loki_stream, "ensure_binary", return_value="/opt/alloy"):
            code, _ = self.run_main(["stream", "--repository", "o/p", "--request-id", "r1", "--stage", "lint",
                                     "--log-path", "/tmp/job.log", "--stop-file", "/tmp/stop", "--secrets-stdin"],
                                    environ={"RUNNER_OS": "Linux"}, stdin=json.dumps({"CI_SECRET_A": SECRET, "OTHER": "ignored"}))
        self.assertEqual(code, 0)
        config = supervise.call_args.kwargs["config"]
        self.assertIn("(", config)
        self.assertIn('"os" = "linux"', config)
        self.assertIn('"project" = "p"', config)
        self.assertRegex(config, r'expression = ".*s3cr3t')
        self.assertNotIn("ignored", config)

    def test_a_local_job_gets_the_source_and_machine_labels_instead_of_os(self):
        with mock.patch.object(loki_stream, "supervise", return_value=0) as supervise, \
             mock.patch.object(loki_stream, "ensure_binary", return_value="/opt/alloy"):
            code, _ = self.run_main(["stream", "--repository", "p", "--request-id", "r1", "--stage", "test", "--log-path", "/tmp/job.log",
                                     "--stop-file", "/tmp/stop", "--source", "local", "--machine", "mac-1"], environ={"RUNNER_OS": "macOS"})
        config = supervise.call_args.kwargs["config"]
        self.assertEqual(code, 0)
        self.assertIn('"source" = "local"', config)
        self.assertIn('"machine" = "mac-1"', config)
        self.assertNotIn('"os"', config)

    def test_a_stdin_that_is_not_json_fails(self):
        code, err = self.run_main(["stream", "--repository", "o/p", "--request-id", "r", "--stage", "lint",
                                   "--log-path", "/tmp/x", "--stop-file", "/tmp/y", "--secrets-stdin"], stdin="not json")
        self.assertEqual(code, 1)
        self.assertIn("not a JSON object", err)


if __name__ == "__main__":
    unittest.main()
