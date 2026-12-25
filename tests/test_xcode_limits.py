"""Time limits of ci.yaml (Agent State NS-50.17): scripts/ci/xcode/time_limit.py and the wrapper of xcodebuild."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import unittest

from tests.xcode_fixture import ROOT, XcodeCase

HELPER = str(ROOT / "scripts/ci/xcode/time_limit.py")
DEAF = "(trap '' TERM; exec sleep 40) > /dev/null 2>&1 & echo $! > child; "  # a child that ignores SIGTERM


def alive(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


class Limits(XcodeCase):
    def test_the_limit_of_one_test_is_passed_to_the_test_run_only(self) -> None:
        self.files({**self.xcode_project(), "ci.yaml": "xcode:\n  test_seconds: 300\n"})
        self.passed(self.run_script("xcode/test.sh"))
        build, run = self.calls()
        self.assertNotIn("-test-timeouts-enabled", build)
        self.assertEqual(run[run.index("-test-timeouts-enabled"):][:6],
                         ["-test-timeouts-enabled", "YES", "-default-test-execution-time-allowance", "300",
                          "-maximum-test-execution-time-allowance", "600"])

    def test_a_call_within_its_limit_keeps_its_arguments_and_exit_code(self) -> None:
        self.files(self.xcode_project())
        self.passed(self.run_script("xcode/build.sh"))
        unlimited = self.calls()
        self.files({"ci.yaml": "xcode:\n  build_minutes: 60\n"})
        self.passed(self.run_script("xcode/build.sh"))
        self.assertEqual(self.calls(), unlimited)
        self.assertEqual(self.run_script("xcode/build.sh", STUB_FAIL="build").returncode, 65)

    def limited(self, program: str, seconds: int) -> subprocess.CompletedProcess:
        report = self.tmp / "report"
        return subprocess.run([sys.executable, str(ROOT / "scripts/ci/xcode/time_limit.py"), "--seconds", str(seconds),
                               "--report", str(report), "--", "sh", "-c", program], capture_output=True, text=True,
                              timeout=60, cwd=self.tmp, env={k: v for k, v in os.environ.items() if k != "CI_REPORT_FILE"})

    def test_a_call_over_its_limit_is_stopped_and_names_the_last_test(self) -> None:
        program = ("echo \"Test Case '-[A first]' started.\"; echo '◇ Test second() started.'; "
                   "echo 'Test Suite X started'; echo waiting; sleep 40")
        began = time.monotonic()
        done = self.limited(program, 2)
        self.assertEqual(done.returncode, 124, done.stderr)
        self.assertLess(time.monotonic() - began, 30)  # the sleeping child was stopped too
        self.assertIn("waiting", done.stdout)
        report = (self.tmp / "report").read_text()
        self.assertIn('level=error rule="time-limit"', report)
        self.assertIn("last test started: ◇ Test second() started.; last output: waiting", report)

    def test_a_call_that_ends_in_time_is_not_reported(self) -> None:
        done = self.limited("echo done; exit 3", 30)
        self.assertEqual((done.returncode, done.stdout), (3, "done\n"))
        self.assertFalse((self.tmp / "report").exists())

    def child_is_gone(self) -> None:
        pid = int((self.tmp / "child").read_text())
        for _ in range(20):
            if not alive(pid):
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        self.fail("a child that ignores SIGTERM is still running")

    def test_after_the_limit_the_whole_group_is_killed_when_the_main_process_ended_at_once(self) -> None:
        self.assertEqual(self.limited(DEAF + "sleep 40", 2).returncode, 124)
        self.child_is_gone()

    def test_the_end_of_the_process_decides_not_the_pipe_and_no_line_is_lost(self) -> None:
        began = time.monotonic()
        done = self.limited("sleep 30 & seq 1 20000; echo done", 8)
        self.assertLess(time.monotonic() - began, 6)
        self.assertEqual((done.returncode, done.stdout.split()), (0, [*map(str, range(1, 20001)), "done"]))

    def test_a_child_in_its_own_session_does_not_hold_the_limit(self) -> None:
        program = f"{sys.executable} -c 'import os,time; os.setsid(); time.sleep(25)' & sleep 40"
        began = time.monotonic()
        self.assertEqual(self.limited(program, 2).returncode, 124)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_cancelled_job_leaves_nothing_behind_within_three_seconds(self) -> None:
        job = subprocess.Popen([sys.executable, HELPER, "--seconds", "60", "--", "sh", "-c", DEAF + "sleep 40"],
                               cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.addCleanup(job.communicate)
        while not (self.tmp / "child").exists() or not (self.tmp / "child").read_text().strip():
            time.sleep(0.05)
        time.sleep(0.3)
        os.killpg(job.pid, signal.SIGTERM)  # as the agent client does, which kills the group after 3 seconds
        self.assertEqual(job.wait(timeout=2.8), 128 + signal.SIGTERM)
        self.child_is_gone()

    def test_a_suite_is_not_named_as_the_hanging_test(self) -> None:
        program = ("echo \"Test case 'A.first()' started\"; echo \"Test suite 'Foo' started on 'Mac'\"; "
                   "echo '◇ Test run started.'; sleep 40")
        self.assertIn("last test started: Test case 'A.first()' started;", self.limited(program, 2).stderr)


if __name__ == "__main__":
    unittest.main()
