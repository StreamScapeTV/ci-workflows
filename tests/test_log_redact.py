"""log_redact.py (Agent State NS-37.12): a job's log hides the literal secret values of the job and nothing else."""
import base64
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "ci"
sys.path.insert(0, str(SCRIPTS))
import log_redact  # noqa: E402
import report_lines  # noqa: E402

VALUE = 'Zq7#made"up\\value/9+x=é'
LINES = "first-made-up-line\n{\n  second made-up line\n}"
UNCHANGED = (
    "file:///home/runner/work/app/app/source/lib/features/account/presentation/widgets/password_field.dart:41:7\n"
    "#0      TokenRefresher.refresh (package:app/core/authentication/token_refresher.dart:118:5)\n"
    "#1      _rootRunUnary (dart:async/zone.dart:1538:47)\n"
    "<asynchronous suspension>\n"
    "test/features/account/password_field_test.dart: 3 failed\n"
    "token=abc\n"
    "Authorization: Bearer made-up-not-a-value\n"
    "-----BEGIN PRIVATE KEY-----\n"
    "  } else {\n"
).encode()


def hidden(values, text: str) -> str:
    return log_redact.Redactor(values)(text.encode()).decode()


class FormTests(unittest.TestCase):
    def test_every_form_of_a_value_is_replaced(self):
        report = report_lines.line_of(report_lines.finding("error", f"got {VALUE} here"))
        for form in (VALUE, json.dumps(VALUE)[1:-1], json.dumps(VALUE, ensure_ascii=False)[1:-1],
                     urllib.parse.quote(VALUE, safe=""), urllib.parse.quote(VALUE, safe="!*'()"),
                     base64.b64encode(VALUE.encode()).decode(), base64.urlsafe_b64encode(VALUE.encode()).decode()):
            self.assertEqual(hidden([VALUE], f"a {form} b\n"), "a [REDACTED] b\n", form)
        self.assertEqual(log_redact.Redactor([VALUE])(report.encode()), b'level=error msg="got [REDACTED] here"')

    def test_base64_without_its_padding_is_replaced(self):
        value = "made-up-value-12"  # its base64 ends in padding
        for padded in (base64.b64encode(value.encode()).decode(), base64.urlsafe_b64encode(value.encode()).decode()):
            self.assertTrue(padded.endswith("="))
            self.assertEqual(hidden([value], f"a {padded.rstrip('=')} b\n"), "a [REDACTED] b\n")

    def test_a_report_field_cut_inside_a_value_keeps_no_start_of_it(self):
        value = "made up secret of several words"
        for message in ("x" * 480 + " then " + value, "got " + value):
            line = report_lines.line_of(report_lines.finding("error", message)) if message.startswith("x") else \
                'level=error test="t" msg="got made up sec [cut]"'
            clean = log_redact.Redactor([value])(line.encode() + b"\n")
            self.assertNotIn(b"made up", clean)
            self.assertIn(b"[REDACTED] [cut]", clean)
        self.assertEqual(hidden([value], "got made up sec [cut]\n"), "got [REDACTED] [cut]\n")
        # long text that is the start of no value stays, spaces or not
        for text in ('level=error msg="' + "y" * 490 + ' [cut]"\n', "got made up sec and more\n", "mad [cut]\n"):
            self.assertEqual(hidden([value], text), text)

    def test_a_decoded_private_key_is_hidden_line_by_line_once_registered(self):
        pem = "-----BEGIN PRIVATE KEY-----\nTWFkZVVwS2V5TGluZU9uZQ\nTWFkZVVwS2V5TGluZVR3bw\n-----END PRIVATE KEY-----\n"
        with tempfile.TemporaryDirectory() as folder:
            register = Path(folder) / "register"
            register.write_bytes(b"")
            # as the shared scripts do right after they decode one
            subprocess.run([sys.executable, str(SCRIPTS / "log_redact.py"), "register"], input=pem.encode(),
                           env={**os.environ, "CI_LOG_SECRETS_FILE": str(register)}, check=True)
            redactor = log_redact.Redactor([], str(register))
            redactor.refresh()
        for line in pem.splitlines():
            self.assertEqual(redactor(f"  {line}\n".encode()), b"  [REDACTED]\n", line)

    def test_several_lines_each_line_and_the_escaped_whole(self):
        for line in ("first-made-up-line", "  second made-up line"):
            self.assertEqual(hidden([LINES], f"> {line}\n"), "> [REDACTED]\n" if line[0] != " " else ">   [REDACTED]\n")
        self.assertEqual(hidden([LINES], f"{json.dumps(LINES)}\n"), '"[REDACTED]"\n')
        report = report_lines.line_of(report_lines.finding("error", LINES))
        self.assertEqual(log_redact.Redactor([LINES])(report.encode()), b'level=error msg="[REDACTED]"')
        self.assertEqual(hidden([LINES], "void main() {\n}\n"), "void main() {\n}\n")  # a brace alone is no secret

    def test_a_short_value_only_as_a_word_of_its_own(self):
        self.assertEqual(hidden(["ab1"], "ab1 cab1 ab12 x=ab1, ab1\n"), "[REDACTED] cab1 ab12 x=[REDACTED], [REDACTED]\n")

    def test_colour_codes_cannot_split_a_value(self):
        self.assertEqual(hidden(["made-up-value"], "\x1b[31mmade-\x1b[0mup-\x07value\x1b[0m end\n"), "[REDACTED] end\n")

    def test_values_that_overlap_leave_no_part(self):
        self.assertEqual(hidden(["made-up-one", "one-and-two"], "made-up-one-and-two\n"), "[REDACTED]\n")

    def test_text_that_is_no_value_of_the_job_is_unchanged_byte_for_byte(self):
        self.assertEqual(log_redact.Redactor([VALUE, LINES, "ab1", "made-up-value"])(UNCHANGED), UNCHANGED)

    def test_the_basic_headers_made_from_the_values_are_hidden(self):
        values = log_redact.values_from({"CI_SECRET_SOURCE_TOKEN": "made-token", "CI_SECRET_REGISTRY_USERNAME": "robot",
                                         "CI_SECRET_REGISTRY_READ_TOKEN": "made-read", "OTHER": "kept"})
        for pair in (b"x-access-token:made-token", b"robot:made-read"):
            header = base64.b64encode(pair).decode()
            self.assertEqual(hidden(values, f"AUTHORIZATION: basic {header}\n"), "AUTHORIZATION: basic [REDACTED]\n")
        self.assertNotIn("kept", values)


class RegisterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.register = self.root / "register"
        self.register.write_bytes(b"")
        self.environ = {"CI_LOG_SECRETS_FILE": str(self.register)}
        self.source = self.root / "stage.log"
        self.source.write_bytes(b"")
        self.filter = log_redact.LineFilter(self.source, self.root / "sent" / "stage.log",
                                            log_redact.Redactor(["made-up-value"], str(self.register)))
        self.filter.prepare()

    def append(self, data: bytes):
        with self.source.open("ab") as stream:
            stream.write(data)

    def sent(self) -> bytes:
        return self.filter.target.read_bytes()

    def test_a_value_split_over_two_writes_is_found(self):
        self.append(b"start\nsee made-up")
        self.filter.pump()
        self.assertEqual(self.sent(), b"start\n")
        self.append(b"-value here\n")
        self.filter.pump()
        self.assertEqual(self.sent(), b"start\nsee [REDACTED] here\n")

    def test_a_value_registered_while_the_job_runs_is_replaced_from_the_next_line(self):
        self.append(b"keychain-made-up\n")
        self.filter.pump()
        log_redact.register("keychain-made-up", self.environ)
        self.append(b"keychain-made-up\n")
        self.filter.pump()
        self.assertEqual(self.sent(), b"keychain-made-up\n[REDACTED]\n")

    def test_the_last_line_without_an_end_is_sent_at_the_end(self):
        self.append(b"one\nmade-up-value")
        self.filter.pump(final=True)
        self.assertEqual(self.sent(), b"one\n[REDACTED]\n")

    def test_an_unreadable_or_malformed_register_sends_nothing_and_names_no_value(self):
        for content in (b'"ok"\nmade-up-value\n', b"[1]\n", b'"cut', None):
            if content is None:
                self.register.unlink()
            else:
                self.register.write_bytes(content)
            self.append(b"made-up-value\n")
            with self.assertRaises(log_redact.RedactError) as caught:
                self.filter.pump()
            self.assertNotIn("made-up", str(caught.exception))
            self.assertEqual(self.sent(), b"")
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertEqual(log_redact.main(["check"], self.environ), 1)
            self.assertNotIn("made-up", errors.getvalue())

    def test_register_without_the_variable_does_nothing_and_never_creates_the_file(self):
        log_redact.register("made-up", {})
        self.register.unlink()
        with self.assertRaises(OSError):
            log_redact.register("made-up", self.environ)
        self.assertFalse(self.register.exists())

    def test_the_program_makes_the_register_and_adds_a_token_with_its_header(self):
        env_file = self.root / "github-env"
        environ = {**os.environ, "RUNNER_TEMP": str(self.root), "GITHUB_ENV": str(env_file)}
        program = [sys.executable, str(SCRIPTS / "log_redact.py")]
        subprocess.run([*program, "init"], env=environ, check=True)
        path = Path(env_file.read_text().strip().split("=", 1)[1])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        subprocess.run([*program, "register", "--basic", "x-access-token"], input=b"made-token",
                       env={**environ, "CI_LOG_SECRETS_FILE": str(path)}, check=True)
        self.assertEqual(log_redact.read_register(str(path)),
                         ["made-token", base64.b64encode(b"x-access-token:made-token").decode()])

    def test_the_signing_keychain_password_is_registered_before_its_first_use(self):
        import apple_signing_keychain
        seen = []

        def command(argv):
            seen.append(log_redact.read_register(str(self.register)))
            return b""

        with mock.patch.dict(os.environ, self.environ):
            apple_signing_keychain.SigningKeychain(Path("/run/x.keychain-db"), command).create("made-up-password")
        self.assertEqual(seen[0], ["made-up-password"])


FAKE_ALLOY = textwrap.dedent('''\
    #!/usr/bin/env python3
    import http.server, re, sys
    addr = [a for a in sys.argv if a.startswith("--server.http.listen-addr=")][0].split("=", 1)[1]
    host, port = addr.split(":")
    paths = re.findall(r'"__path__" = "([^"]+)"', open(sys.argv[-1]).read())
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            count = sum(1 for path in paths for line in open(path, "rb").read().split(b"\\n") if line)
            body = "Alloy is ready.\\n" if self.path == "/-/ready" else (
                'loki_source_file_read_lines_total{path="x"} %d\\nloki_write_sent_entries_total{host="h"} %d\\n' % (count, count))
            self.send_response(200); self.end_headers(); self.wfile.write(body.encode())
        def log_message(self, *a): pass
    http.server.HTTPServer((host, int(port)), H).serve_forever()
''')


@unittest.skipIf(os.name == "nt", "the fake Alloy is a script")
class ShipperProcessTests(unittest.TestCase):
    """loki_stream.py as the real process: what Alloy gets to read is what leaves the runner."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        alloy = self.root / "alloy"
        alloy.write_text(FAKE_ALLOY)
        alloy.chmod(0o755)
        self.register = self.root / "register"
        self.register.write_bytes(b"")
        self.log = self.root / "stage.log"
        self.log.write_bytes(b"")
        self.report = self.root / "report.log"
        self.report.write_bytes(b"")
        self.stop = self.root / "stop"
        self.env = {**os.environ, "LOKI_ALLOY_BIN": str(alloy), "CI_LOG_SECRETS_FILE": str(self.register)}

    def start(self, stdin: str) -> subprocess.Popen:
        process = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "loki_stream.py"), "stream", "--secrets-stdin", "--repository", "o/p",
             "--request-id", "r", "--stage", "test", "--log-path", str(self.log), "--report-path", str(self.report),
             "--stop-file", str(self.stop)], stdin=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env, text=True)
        process.stdin.write(stdin)
        process.stdin.close()
        self.addCleanup(process.kill)
        return process

    def finish(self, process):
        self.stop.write_text("")
        process.wait(timeout=60)
        errors = process.stderr.read()
        process.stderr.close()
        return process.returncode, errors

    def test_the_log_and_the_report_arrive_redacted_and_the_rest_unchanged(self):
        process = self.start(json.dumps({"CI_SECRET_A": "made-up-value"}))
        log_redact.register("made-during-the-job", self.env)
        with self.log.open("ab") as stream:
            stream.write(UNCHANGED + b"made-up-value made-during-the-job")
        self.report.write_text('level=error msg="made-up-value"\n')
        self.assertEqual(self.finish(process), (0, ""))
        self.assertEqual((self.root / "sent/stage.log").read_bytes(), UNCHANGED + b"[REDACTED] [REDACTED]\n")
        self.assertEqual((self.root / "sent/report.log").read_text(), 'level=error msg="[REDACTED]"\n')

    def test_the_actions_own_start_and_stop_hand_the_values_to_the_shipper(self):
        action = (ROOT / "actions/loki-log-stream/action.yml").read_text(encoding="utf-8")
        script = textwrap.dedent(action.split("STREAM_INTERVAL: ${{ inputs.interval_seconds }}\n      run: |\n", 1)[1])
        env = {**self.env, "RUNNER_TEMP": str(self.root), "GITHUB_ACTION_PATH": str(ROOT / "actions/loki-log-stream"),
               "STREAM_LOKI_URL": "https://loki.example.test", "STREAM_REPOSITORY": "o/p", "STREAM_REQUEST_ID": "r",
               "STREAM_STAGE": "test", "STREAM_LOG_PATH": str(self.log), "STREAM_REPORT_PATH": "", "STREAM_INTERVAL": "2",
               "CI_SECRET_A": "made-up value\nof two lines"}
        output = self.root / "step.out"

        def phase(name):
            with output.open("w") as out:  # a file: the background shipper must not hold a pipe of this test
                code = subprocess.run(["bash", "-c", script], env={**env, "STREAM_PHASE": name}, stdout=out,
                                      stderr=subprocess.STDOUT, timeout=120).returncode
            self.assertEqual(code, 0, output.read_text())

        phase("start")
        self.log.write_text("made-up value\nof two lines\nkept\n")
        phase("stop")
        self.assertEqual((self.root / "sent/stage.log").read_text(), "[REDACTED]\n[REDACTED]\nkept\n")

    def test_a_register_that_cannot_be_read_fails_with_nothing_sent(self):
        self.register.write_text("made-up-value\n")
        self.log.write_text("made-up-value\n")
        code, errors = self.finish(self.start("{}"))
        self.assertEqual(code, 1)
        self.assertNotIn("made-up", errors)
        self.assertFalse((self.root / "sent/stage.log").exists())


if __name__ == "__main__":
    unittest.main()
