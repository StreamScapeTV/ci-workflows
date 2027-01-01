"""Report lines (Agent State NS-37.6 to 37.8): scripts/ci/report_lines.py over reports the real tools wrote.

tests/fixtures/reports/ holds what ruff, pytest, ESLint, Node, Jest, Vitest, Flutter, Dart, SwiftLint, swift test,
xcresulttool, Gradle, Android lint, the C# compiler, dotnet format and dotnet test wrote on GitHub's runners (ASS#865);
``@ROOT@`` stands for the checkout they ran in. xcresult-location.json is of Xcode 27.3 on a Mac, which states the
place of a failed test.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "scripts/ci/report_lines.py"
FIXTURES = ROOT / "tests/fixtures/reports"
sys.path.insert(0, str(ROOT / "scripts/ci"))
import node_report_tool  # noqa: E402


class Checkout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def fixture(self, name: str) -> str:
        target = self.tmp / name
        target.write_text((FIXTURES / name).read_text(encoding="utf-8").replace("@ROOT@", self.root.as_posix()),
                          encoding="utf-8")
        return str(target)

    def program(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        base = {k: v for k, v in os.environ.items() if k != "CI_REPORT_FILE"}
        return subprocess.run([sys.executable, str(PROGRAM), *args], cwd=self.root, env={**base, **env},
                              capture_output=True, text=True)

    def lines(self, format: str, *fixtures: str, extra: tuple = ()) -> list[str]:
        done = self.program(format, *(self.fixture(f) for f in fixtures), *extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()


class EveryFormat(Checkout):
    def check(self, lines: list[str], last: str, *expected: str) -> None:
        self.assertEqual(lines[-1], last, lines)
        for start in expected:
            self.assertTrue([line for line in lines[:-1] if line.startswith(start)], f"{start} not in {lines}")

    def test_swift_format_findings_are_errors_once_each(self):
        lines = self.lines("swift-format", "swift-format.txt", extra=("--strict",))
        self.check(lines, 'level=info report="swift-format" errors=4 warnings=0',
                   'level=error rule="Indentation" file="App/A.swift" line=2 msg="unindent by 4 spaces"')

    def test_ruff_marks_everything_error(self):
        lines = self.lines("sarif", "ruff.sarif", extra=("--tool", "ruff"))
        self.check(lines, 'level=info report="ruff" errors=5 warnings=0',
                   'level=error rule="F401" file="cart.py" line=1 msg="`os` imported but unused"')

    def test_pytest_names_the_test_file_and_line(self):
        lines = self.lines("junit", "pytest.xml", extra=("--tool", "pytest"))
        self.check(lines, 'level=info report="pytest" errors=2 warnings=0 tests=4 passed=1 failed=2 skipped=1',
                   'level=error test="tests.test_cart.TestCart.test_adds_tax" file="tests/test_cart.py" line=5 '
                   'msg="AssertionError: say \\"tax\\"\\n  second\\tline \\\\ back',
                   'level=error test="tests.test_broken" file="tests/test_broken.py" msg="collection failure: E   SyntaxError: invalid syntax"')

    def test_eslint_warning_is_warn(self):
        lines = self.lines("eslint", "eslint.json", extra=("--tool", "eslint"))
        self.check(lines, 'level=info report="eslint" errors=1 warnings=1',
                   'level=warn rule="no-unused-vars" file="src/a.js" line=1',
                   'level=error rule="no-debugger" file="src/a.js" line=2')

    def test_node_jest_and_vitest(self):
        node = self.lines("junit", "node.xml", extra=("--tool", "node"))
        self.check(node, 'level=info report="node" errors=5 warnings=0 tests=8 passed=2 failed=5 skipped=1',
                   'level=error test="cart.adds tax" msg="say \\"tax\\"')
        jest = self.lines("jest", "jest.json", extra=("--tool", "jest"))
        self.check(jest, 'level=info report="jest" errors=2 warnings=0 tests=3 passed=1 failed=1 skipped=1',
                   'level=error test="cart adds tax" file="jt/a.test.cjs" line=1 msg="Error: expect',
                   'level=error file="jt/b.test.cjs" msg="')
        vitest = self.lines("jest", "vitest.json", extra=("--tool", "vitest"))
        self.check(vitest, 'level=info report="vitest" errors=2 warnings=0 tests=3 passed=1 failed=1 skipped=1',
                   'level=error test="cart adds tax" file="vt/a.test.js" msg="', 'level=error file="vt/b.test.js" msg="')

    def test_flutter_test_with_a_file_that_does_not_compile(self):
        lines = self.lines("flutter-test", "flutter-test.jsonl")
        self.check(lines, 'level=info report="flutter-test" errors=4 warnings=0 tests=4 passed=1 failed=2 skipped=1',
                   'level=error file="test/broken_test.dart" msg="Failed to load',
                   'level=error test="cart adds tax" file="test/cart_test.dart" line=5 msg="Expected: <13>\\n  Actual: <12>',
                   'level=error test="widget fails" file="test/cart_test.dart" line=9 msg="')
        self.assertNotIn('msg="x"', "\n".join(lines), "what a test printed is not a report line")

    def test_dart_analyze_and_format(self):
        strict = self.lines("dart-analyze", "dart-analyze.json", extra=("--strict",))
        self.check(strict, 'level=info report="dart-analyze" errors=2 warnings=0',
                   'level=error rule="unused_local_variable" file="lib/cart.dart" line=2')
        for name, text in (("lib/badformat.dart", "int   x=1;\n"),
                           ("lib/cart.dart", "int total(int a) {\n  var unused = 1;\n  return a + 2;\n}\n")):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text(text)
        (self.root / "test").mkdir()
        (self.root / "test/cart_test.dart").write_text("changed\n")
        lines = self.lines("dart-format", "dart-format.json")
        self.check(lines, 'level=info report="dart-format" errors=2 warnings=0',
                   'level=error rule="dart-format" file="lib/badformat.dart"')
        self.assertNotIn('file="lib/cart.dart"', "\n".join(lines))

    def test_swiftlint_and_swift_testing(self):
        lint = self.lines("sarif", "swiftlint.sarif", extra=("--tool", "swiftlint"))
        self.assertTrue(lint[-1].startswith('level=info report="swiftlint" errors='), lint)
        self.assertTrue(all(line.startswith("level=error rule=") for line in lint[:-1]))
        test = self.lines("junit", "swift-testing.xml", extra=("--tool", "swift-test"))
        self.assertEqual(test, ['level=error test="CartTests.addsTaxSwiftTesting()" '
                                'msg="Expectation failed: total(10) == 13 (error): swift testing tax"',
                                'level=info report="swift-test" errors=1 warnings=0 tests=2 passed=1 failed=1 skipped=0'])

    def test_xcresult_of_the_build_and_of_the_tests(self):
        lines = self.lines("xcresult", "xcresult-build.json", "xcresult-tests.json")
        self.check(lines, 'level=info report="xcresult" errors=2 warnings=1 tests=5 passed=2 failed=2 skipped=1',
                   'level=warn rule="No-usage" file="Sources/Cart/Cart.swift" line=2',
                   'level=error test="CartTests.testAddsTax()" msg="CartTests.swift:5: XCTAssertEqual failed',
                   'level=error test="addsTaxSwiftTesting()" msg="')

    def test_xcresult_failed_test_names_its_file_and_line(self):
        lines = self.lines("xcresult", "xcresult-location.json")
        self.check(lines, 'level=info report="xcresult" errors=1 warnings=0 tests=1 passed=0 failed=1 skipped=0',
                   'level=error test="oneBrokenExpectation()" '
                   'file="Packages/KubeCore/Tests/KubeModelTests/ReportLiveCheckTests.swift" line=6 msg="Expectation failed')

    def test_gradle_and_android_lint(self):
        lines = self.lines("junit", "gradle-junit.xml", extra=("--tool", "gradle"))
        self.check(lines, 'level=info report="gradle" errors=1 warnings=0 tests=3 passed=1 failed=1 skipped=1',
                   'level=error test="p.CartTest.addsTax" msg="java.lang.AssertionError: say \\"tax\\"')
        lint = self.lines("android-lint", "android-lint.xml")
        self.check(lint, 'level=info report="android-lint" errors=1 warnings=4',
                   'level=error rule="NewApi" file="app/src/main/java/p/Cart.java" line=4')

    def test_dotnet(self):
        build = self.lines("sarif", "compiler.sarif", extra=("--tool", "dotnet-build"))
        self.assertIn('level=warn rule="CS0168" file="Lib/Cart.cs" line=3', "\n".join(build))
        self.assertNotIn("CA1", "\n".join(build), "a note is no warning")
        fmt = self.lines("dotnet-format", "dotnet-format.json")
        self.check(fmt, 'level=info report="dotnet-format" errors=5 warnings=0',
                   'level=error rule="WHITESPACE" file="Lib/Cart.cs" line=2')
        test = self.lines("trx", "dotnet.trx", extra=("--tool", "dotnet-test"))
        self.assertEqual(test, ['level=error test="CartTests.AddsTax" msg="Assert.Equal() Failure: Values differ\\nExpected: 13\\nActual:   12"',
                                'level=info report="dotnet-test" errors=1 warnings=0 tests=3 passed=1 failed=1 skipped=1'])


class TheLine(Checkout):
    def one(self, message: str, *args: str) -> str:
        done = self.program("line", "error", *args, "--", message)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.count("\n"), 1)
        return done.stdout.rstrip("\n")

    def test_quotes_backslash_tab_colours_and_three_lines_are_one_line(self):
        line = self.one('say "x" \\ \tb\x1b[31mred\x1b[0m\x07\r\ntwo\nthree', "--rule", "r", "--file", "a.sql", "--line", "3")
        self.assertEqual(line, 'level=error rule="r" file="a.sql" line=3 msg="say \\"x\\" \\\\ \\tbred\\ntwo\\nthree"')

    def test_a_file_outside_the_checkout_is_left_out(self):
        self.assertEqual(self.one("m", "--file", "/etc/hosts"), 'level=error msg="m"')

    def test_lengths_are_as_written_cut_at_a_space_and_never_inside_an_escape(self):
        line = self.one("word " * 1000)
        value = line[len('level=error msg="'):-1]
        self.assertLessEqual(len(value), 500)
        self.assertTrue(value.endswith("word [cut]"), value[-30:])
        value = self.one('"' * 5000, "--test", "t" * 5000)
        msg = value.split(' msg="')[1][:-1]
        self.assertLessEqual(len(msg), 500)
        self.assertTrue(msg.endswith('\\" [cut]'))
        self.assertLessEqual(len(value.split('test="')[1].split('"')[0]), 256)

    def test_text_is_hidden_by_no_pattern_here(self):  # NS-37.12: the job's values are replaced where the line is sent
        self.assertEqual(self.one("token=abc -----BEGIN PRIVATE KEY-----"), 'level=error msg="token=abc -----BEGIN PRIVATE KEY-----"')

    def test_lines_go_to_the_report_file_and_only_there(self):
        target = self.tmp / "report"
        target.write_text("")
        done = self.program("line", "warn", "m", CI_REPORT_FILE=str(target))
        self.assertEqual((done.stdout, target.read_text()), ("", 'level=warn msg="m"\n'))

    def test_1500_errors_give_1000_lines_and_the_full_number(self):
        issues = "".join(f'<issue id="x" severity="Error" message="m{i}"/>' for i in range(1500))
        (self.tmp / "lint.xml").write_text(f"<issues>{issues}</issues>")
        lines = self.program("android-lint", str(self.tmp / "lint.xml")).stdout.splitlines()
        self.assertEqual(len(lines), 1001)
        self.assertEqual(lines[-1], 'level=info report="android-lint" errors=1500 warnings=0')

    def test_a_passing_test_named_error_gives_none_and_a_failing_one_named_fine_gives_one(self):
        (self.tmp / "r.xml").write_text('<testsuite><testcase name="is no error"/><testcase name="all fine">'
                                        '<failure message="no"/></testcase></testsuite>')
        lines = self.program("junit", str(self.tmp / "r.xml")).stdout.splitlines()
        self.assertEqual(lines[:-1], ['level=error test="all fine" msg="no"'])

    def test_a_missing_or_broken_report_is_said_and_gives_no_line(self):
        (self.tmp / "bad.xml").write_text("<nope")
        for report in (str(self.tmp / "none.xml"), str(self.tmp / "bad.xml")):
            done = self.program("junit", report)
            self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
            self.assertIn("report:", done.stderr)


class NodeScripts(unittest.TestCase):
    def test_only_one_command_that_begins_with_a_known_tool(self):
        for script, tool in (("eslint .", "eslint"), ('eslint "src/**/*.{js,ts}"', "eslint"), ("jest --ci", "jest"),
                             ("vitest run", "vitest"), ("node --test", "node"), ("node --import tsx --test test/*.ts", "node"),
                             ("tsc && eslint .", ""), ("eslint . || true", ""), ("eslint . > out", ""), ("npx eslint .", ""),
                             ("node test.js", ""), ("node --test --test-reporter=dot", ""), ("eslint $(git ls-files)", "")):
            self.assertEqual(node_report_tool.tool_of(script), tool, script)


@unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "node is not installed")
class NodeTestRunner(Checkout):
    def test_a_test_that_starts_node_test_itself_leaves_the_report_whole(self):
        (self.root / "package.json").write_text(json.dumps({"name": "n", "version": "1.0.0", "private": True, "scripts": {
            "test": "node --test", "postinstall": "node -e \"require('fs').mkdirSync('node_modules',{recursive:true})\""}}))
        (self.root / "package-lock.json").write_text(json.dumps({"name": "n", "version": "1.0.0", "lockfileVersion": 3,
                                                               "requires": True, "packages": {"": {"name": "n", "version": "1.0.0"}}}))
        (self.root / "inner").mkdir()
        (self.root / "inner/i.cjs").write_text("for (let i = 0; i < 300; i++) require('node:test')(`INNER ${i}`, () => {});\n")
        (self.root / "test").mkdir()
        (self.root / "test/n.test.cjs").write_text(
            "const test = require('node:test');\n"
            "const { spawnSync } = require('node:child_process');\n"
            "test('outer fails', () => { throw new Error('boom'); });\n"
            "test('runs its own', () => {\n"
            "  const env = { ...process.env };\n"
            "  delete env.NODE_TEST_CONTEXT;\n"
            "  spawnSync(process.execPath, ['--test', 'inner/i.cjs'], { env, stdio: 'ignore' });\n"
            "});\n")
        report = self.tmp / "report"
        report.write_text("")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CI_", "NODE_"))}
        done = subprocess.run(["bash", str(ROOT / "scripts/ci/node/test.sh")], cwd=self.root, capture_output=True, text=True,
                              env={**env, "CI_REPORT_FILE": str(report)})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        lines = [line.replace(' file="test/n.test.cjs"', "") for line in report.read_text().splitlines()]  # by Node's version
        self.assertEqual(lines, [
            'level=error test="outer fails" msg="boom"',
            'level=info report="node" errors=1 warnings=0 tests=2 passed=1 failed=1 skipped=0'], done.stdout + done.stderr)


# ---- the stage scripts with stub tools: the report, the exit code of the tool, the variable

# A stub for every tool: writes the report its arguments name (from a fixture) and exits STUB_EXIT.
STUB = f"""#!{sys.executable}
import json, os, shutil, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
if args[:1] == ["ci"]:
    os.makedirs("node_modules", exist_ok=True)
if args[:1] in (["pub"], ["ci"]) or name in ("nproc", "pip"):
    print(4)
    sys.exit()
with open(os.environ["SEEN"] + ".args", "a") as seen:
    seen.write(json.dumps([name, *args]) + "\\n")
with open(os.environ["SEEN"], "a") as seen:
    seen.write(name + " " + os.environ.get("CI_REPORT_FILE", "-") + os.environ.get("CI_REPORT_TOOL", "-") + "\\n")
fixtures = os.environ["FIXTURES"]
def put(fixture, path):
    if os.environ.get("STUB_CRASH") != "1":
        shutil.copy(os.path.join(fixtures, fixture), path)
if name == "flutter" and "--file-reporter" in args:
    put("flutter-test.jsonl", args[args.index("--file-reporter") + 1].partition(":")[2])
if name == "npm" and "--output-file" in args:
    put("eslint.json", args[args.index("--output-file") + 1])
if name == "ruff":
    put("ruff.sarif", args[args.index("--output-file") + 1])
for arg in args:
    if arg.startswith("--junitxml="):
        put("pytest.xml", arg.partition("=")[2])
if name == "swift":
    put("swift-testing.xml", args[args.index("--xunit-output") + 1].replace(".xml", "-swift-testing.xml"))
if name == "dotnet" and args[:1] == ["format"]:
    put("dotnet-format.json", os.path.join(args[args.index("--report") + 1], "format-report.json"))
if name == "gradlew":
    os.makedirs("app/build/test-results/testDebugUnitTest", exist_ok=True)
    put("gradle-junit.xml", "app/build/test-results/testDebugUnitTest/TEST-p.xml")
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
"""

CELLS = (("flutter/test", "flutter-test"), ("node/lint", "eslint"), ("python/lint", "ruff"), ("python/test", "pytest"),
         ("swiftpm/test", "swift-test"), ("dotnet/lint", "dotnet-format"), ("gradle/test", "gradle"))


class StageScripts(Checkout):
    def setUp(self) -> None:
        super().setUp()
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for tool in ("flutter", "npm", "ruff", "python", "pip", "swift", "dotnet", "nproc"):
            (bin_dir / tool).write_text(STUB)
            (bin_dir / tool).chmod(0o755)
        (self.root / "gradlew").write_text(STUB)
        (self.root / "gradlew").chmod(0o755)
        (self.root / "app").mkdir()
        (self.root / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint ."}}))
        (self.root / "package-lock.json").write_text("{}")
        (self.root / "ruff.toml").write_text("")
        (self.root / "test_a.py").write_text("")
        (self.root / ".venv/bin").mkdir(parents=True)
        (self.root / ".venv/bin/activate").write_text("")
        subprocess.run(["git", "add", "test_a.py"], cwd=self.root, check=True)
        self.report = self.tmp / "report"
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("CI_", "NODE_OPTIONS"))},
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FIXTURES": str(FIXTURES),
                    "SEEN": str(self.tmp / "seen"), "CI_REPORT_TOOL": str(PROGRAM)}

    def run_stage(self, cell: str, with_file: bool = True, **env: str) -> subprocess.CompletedProcess[str]:
        self.report.write_text("")
        extra = {"CI_REPORT_FILE": str(self.report)} if with_file else {}
        return subprocess.run(["bash", str(ROOT / f"scripts/ci/{cell}.sh")], cwd=self.root,
                              env={**self.env, **extra, **env}, capture_output=True, text=True)

    def test_each_cell_writes_its_report_and_keeps_the_exit_code_of_the_tool(self):
        for cell, tool in CELLS:
            for code in (0, 1, 3):
                with self.subTest(cell=cell, code=code):
                    done = self.run_stage(cell, STUB_EXIT=str(code))
                    self.assertEqual(done.returncode, code, done.stderr)
                    self.assertIn(f'level=info report="{tool}"', self.report.read_text(), done.stdout + done.stderr)
                    self.assertNotIn("level=info report=", done.stdout)
        seen = (self.tmp / "seen").read_text().split()
        self.assertEqual(set(seen[1::2]), {"--"}, "no tool gets CI_REPORT_FILE or CI_REPORT_TOOL")

    def test_flutter_lint_names_the_unformatted_file_when_a_source_holds_a_line_separator(self):
        # like `dart format --output=json`: one object per file, U+2028 of a source written as it is, exit 1
        (self.tmp / "bin/dart").write_text(f"""#!{sys.executable}
import json, sys
for name in ("a.dart", "b.dart"):
    with open(name, "rb") as handle:
        source = handle.read().decode().replace("   ", " ")
    sys.stdout.buffer.write((json.dumps({{"path": name, "source": source}}, ensure_ascii=False) + chr(10)).encode())
sys.exit(1)
""")
        (self.tmp / "bin/dart").chmod(0o755)
        (self.root / "a.dart").write_bytes("const s = '\u2028';\n".encode())
        (self.root / "b.dart").write_text("int   x = 1;\n")
        done = self.run_stage("flutter/lint")
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(self.report.read_text().splitlines(), [
            'level=error rule="dart-format" file="b.dart" msg="not formatted: dart format would change this file"',
            'level=info report="dart-format" errors=1 warnings=0'], done.stderr)

    def test_without_the_variable_the_lines_are_in_the_output_and_nothing_else_changes(self):
        for cell, tool in CELLS:
            with self.subTest(cell=cell):
                done = self.run_stage(cell, with_file=False, STUB_EXIT="1")
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(f'level=info report="{tool}"', done.stdout)
                self.assertEqual(self.report.read_text(), "")

    def test_a_tool_that_crashes_without_a_report_gives_no_line_and_says_so(self):
        stale = self.root / "app/build/test-results/testDebugUnitTest/TEST-old.xml"
        stale.parent.mkdir(parents=True)
        stale.write_text('<testsuite><testcase name="old"/></testsuite>')
        for cell, tool in CELLS:
            with self.subTest(cell=cell):
                done = self.run_stage(cell, STUB_EXIT="2", STUB_CRASH="1")
                self.assertEqual((done.returncode, self.report.read_text()), (2, ""), done.stderr)
                self.assertIn(f"report: no {tool} report", done.stderr)

    def test_the_report_options_of_a_targeted_run_are_not_among_the_tests(self):
        (self.root / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}))
        for cell, option in (("flutter/test", "--file-reporter"), ("python/test", "--junitxml="), ("node/test", "--json")):
            with self.subTest(cell=cell):
                (self.tmp / "seen.args").write_text("")
                done = self.run_stage(cell, CI_TEST_SELECTORS="one two")
                self.assertEqual(done.returncode, 0, done.stderr)
                call = [json.loads(line) for line in (self.tmp / "seen.args").read_text().splitlines()][-1]
                after = call[call.index("--") + 1:]
                if call[0] == "npm":  # npm's own `--`: jest gets its options, then the tests, and no second `--`
                    self.assertEqual(([w for w in after if not w.startswith("--")], after[-2:]), (["one", "two"], ["one", "two"]))
                    self.assertIn(option, after)
                else:
                    self.assertEqual(after, ["one", "two"])
                    self.assertTrue([w for w in call[:call.index("--")] if w.startswith(option)], call)

    def test_gradle_keeps_the_reports_of_an_earlier_run_and_reads_only_new_ones(self):
        old = self.root / "app/build/test-results/testDebugUnitTest/TEST-old.xml"
        old.parent.mkdir(parents=True)
        old.write_text('<testsuite><testcase name="old"><failure message="of an earlier run"/></testcase></testsuite>')
        os.utime(old, (1, 1))
        done = self.run_stage("gradle/test", STUB_CRASH="1")  # Gradle ran nothing anew
        self.assertEqual((done.returncode, self.report.read_text()), (0, ""), done.stderr)
        self.assertIn("no new gradle report", done.stdout)
        self.assertNotIn("report:", done.stderr)
        self.assertEqual(self.run_stage("gradle/test").returncode, 0)
        self.assertTrue(old.exists())
        self.assertNotIn("of an earlier run", self.report.read_text())
        self.assertIn('report="gradle"', self.report.read_text())

    def test_a_lint_script_of_several_commands_has_no_report(self):
        (self.root / "package.json").write_text(json.dumps({"scripts": {"lint": "tsc && eslint ."}}))
        done = self.run_stage("node/lint", STUB_EXIT="1")
        self.assertEqual((done.returncode, self.report.read_text()), (1, ""), done.stderr)


if __name__ == "__main__":
    unittest.main()
