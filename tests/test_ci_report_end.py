"""The run reports its own end to Agent State (ci-workflows #1301): ci_report_end.py and ci-report-end.yml."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import unittest
import urllib.error

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_report_end", ROOT / "scripts/ci/ci_report_end.py")
assert SPEC and SPEC.loader
report_end = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report_end)

REQUEST_ID = "00000000-0000-4000-8000-000000000001"
ENVIRON = {"REQUEST_ID": REQUEST_ID, "REPOSITORY": "StreamScapeTV/example-service", "OPERATION": "test",
           "RESULTS": "success success skipped", "GITHUB_REPOSITORY": "StreamScapeTV/ci-workflows",
           "GITHUB_RUN_ID": "7", "GITHUB_TOKEN": "t", "AGENT_STATE_SUPABASE_URL": "https://state.example",
           "AGENT_STATE_SUPABASE_SECRET_KEY": "k"}


def steps_job(**verdicts: str) -> dict:
    steps = []
    for operation, verdict in verdicts.items():
        steps.append({"name": f"stage {operation} requested", "conclusion": "success"})
        steps += [{"name": f"stage {operation} {word}", "conclusion": "success" if word == verdict else "skipped"}
                  for word in ("passed", "failed", "skipped")]
    return {"name": "python / python / stages", "conclusion": "success", "runner_name": "r", "steps": steps}


class Remote:
    """GitHub's job list and Agent State's list of open runs and ``report_runner_ci_run``."""

    def __init__(self, jobs: list[dict], codes: list[object] | None = None, **row: object) -> None:
        self.jobs, self.codes, self.reports = jobs, list(codes or []), []
        self.runs = [{"id": REQUEST_ID, "project_key": "example", "state": "dispatched", **row}]

    def __call__(self, request, timeout):
        if "api.github.com" in request.full_url:
            return io.BytesIO(json.dumps({"jobs": self.jobs}).encode())
        if request.full_url.endswith("/list_remote_runner_ci_runs"):
            return io.BytesIO(json.dumps({"ok": True, "runs": self.runs}).encode())
        self.reports.append(json.loads(request.data))
        code = self.codes.pop(0) if self.codes else "ok"
        if isinstance(code, int):
            raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO())
        return io.BytesIO(json.dumps({"ok": code == "ok", "code": code}).encode())


def run(remote: Remote, **environ: str) -> str:
    return report_end.report({**ENVIRON, **environ}, opener=remote, sleep=lambda _seconds: None)


class ReportTests(unittest.TestCase):
    def test_a_passing_run_is_reported_running_then_passed_with_its_stages(self):
        remote = Remote([steps_job(lint="failed", test="passed")])
        run(remote)
        prefix = f"logs/example-service/{REQUEST_ID}/"
        self.assertEqual([r["p_project_key"] for r in remote.reports], ["example", "example"])
        self.assertEqual(remote.reports[0]["p_run"], {"id": REQUEST_ID, "state": "running", "log_prefix": prefix})
        self.assertEqual(remote.reports[1]["p_run"], {
            "id": REQUEST_ID, "state": "passed", "stage": None, "summary": "passed (reported by the workflow)",
            "log_prefix": prefix, "stages": [{"name": "lint", "state": "completed", "conclusion": "warning"},
                                             {"name": "test", "state": "completed", "conclusion": "success"}]})

    def test_a_failed_job_is_reported_failed(self):
        remote = Remote([steps_job(test="failed")])
        run(remote, RESULTS="success failure skipped")
        self.assertEqual(remote.reports[-1]["p_run"]["state"], "failed")
        self.assertEqual(remote.reports[-1]["p_run"]["stages"][0]["conclusion"], "failure")

    def test_a_cancelled_run_is_reported_cancelled_even_without_a_runner(self):
        remote = Remote([{"name": "python", "conclusion": "cancelled", "steps": [], "runner_name": None}])
        run(remote, RUN_CANCELLED="true", RESULTS="success cancelled")
        self.assertEqual([r["p_run"]["state"] for r in remote.reports], ["cancelled"])

    def test_a_job_that_got_no_runner_is_left_to_the_broker(self):
        remote = Remote([{"name": "python", "conclusion": "cancelled", "steps": [], "runner_name": ""}])
        self.assertIn("ci-broker", run(remote, RESULTS="success cancelled"))
        self.assertEqual(remote.reports, [])

    def test_a_request_no_longer_open_is_left_as_it_is(self):
        remote = Remote([steps_job(test="passed")])
        remote.runs = []
        self.assertIn("ended already", run(remote))
        self.assertEqual(remote.reports, [])

    def test_a_request_ended_between_the_two_reports_is_left_as_it_is(self):
        remote = Remote([steps_job(test="passed")], ["ok", "already_final"])
        self.assertEqual(run(remote), "the request has ended already")

    def test_a_running_request_gets_one_report(self):
        remote = Remote([steps_job(test="passed")], state="running", log_prefix="logs/a/b/")
        run(remote)
        self.assertEqual([r["p_run"]["log_prefix"] for r in remote.reports], ["logs/a/b/"])

    def test_a_failure_of_a_run_asked_to_cancel_is_cancelled(self):
        remote = Remote([steps_job(test="failed")], cancel_requested_at="2026-12-10T00:00:00Z")
        run(remote, RESULTS="failure")
        self.assertEqual([r["p_run"]["state"] for r in remote.reports], ["cancelled"])

    def test_a_server_error_is_tried_again(self):
        remote = Remote([steps_job(test="passed")], [503, "ok", "ok"])
        run(remote)
        self.assertEqual([r["p_run"]["state"] for r in remote.reports], ["running", "running", "passed"])

    def test_the_stages_of_the_job_named_workflows_are_merged_by_operation(self):
        jobs = [{"name": "test / plan", "conclusion": "success"}, {"name": "test / execute", "conclusion": "failure"},
                {"name": "release / release", "conclusion": "skipped"}]
        self.assertEqual(report_end.stages(jobs, "test", "failed"),
                         [{"name": "test", "state": "completed", "conclusion": "failure"},
                          {"name": "release", "state": "completed", "conclusion": "skipped"}])

    def test_a_quality_run_is_one_stage_with_the_run_s_verdict(self):
        self.assertEqual(report_end.stages([], "quality", "failed"),
                         [{"name": "quality", "state": "completed", "conclusion": "failure"}])

    def test_a_report_that_cannot_be_made_never_fails_the_run(self):
        self.assertEqual(report_end.main({**ENVIRON, "AGENT_STATE_SUPABASE_URL": ""}), 0)


class WorkflowTests(unittest.TestCase):
    def test_every_entry_workflow_ends_in_the_report_job_after_all_other_jobs(self):
        for ecosystem in ("gradle", "xcode", "python", "node", "dotnet"):
            jobs = yaml.safe_load((ROOT / f".github/workflows/ci-{ecosystem}.yml").read_text())["jobs"]
            job = jobs["report"]
            self.assertEqual(list(jobs)[-1], "report", ecosystem)
            self.assertEqual(job["needs"], [name for name in jobs if name != "report"], ecosystem)
            self.assertEqual(job["if"], "${{ always() }}")
            self.assertEqual(job["uses"], "./.github/workflows/ci-report-end.yml")
            self.assertEqual(job["with"]["results"], "${{ join(needs.*.result, ' ') }}")
            self.assertEqual(job["permissions"], {"contents": "read", "actions": "read"})

    def test_the_report_job_cannot_fail_the_run_and_ends_in_time(self):
        job = yaml.safe_load((ROOT / ".github/workflows/ci-report-end.yml").read_text())["jobs"]["report"]
        self.assertIs(job["continue-on-error"], True)
        for step in job["steps"]:
            self.assertIs(step.get("continue-on-error"), True, step["name"])
        self.assertLess(sum(step["timeout-minutes"] for step in job["steps"]), job["timeout-minutes"])
        calls = 3  # the open runs, running, the end
        slowest_call = (report_end.ATTEMPTS * report_end.CALL_TIMEOUT_SECONDS
                        + (report_end.ATTEMPTS - 1) * report_end.DELAY_SECONDS)
        self.assertLess(report_end.JOBS_TIMEOUT_SECONDS + calls * slowest_call, job["steps"][-1]["timeout-minutes"] * 60)

    def test_a_cancelled_run_is_told_to_the_report(self):
        steps = yaml.safe_load((ROOT / ".github/workflows/ci-report-end.yml").read_text())["jobs"]["report"]["steps"]
        note = next(step for step in steps if step.get("if") == "${{ cancelled() }}")
        self.assertEqual(note["run"], 'echo "RUN_CANCELLED=true" >> "${GITHUB_ENV}"')
        self.assertLess(steps.index(note), len(steps) - 1)
        self.assertEqual(steps[-1]["if"], "${{ always() }}")


if __name__ == "__main__":
    unittest.main()
