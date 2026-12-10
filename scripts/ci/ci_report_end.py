#!/usr/bin/env python3
"""Report the end of a Central CI run to Agent State from the run itself (ci-workflows #1301, owner decision 9 Dec 2026).

The last job of an entry workflow calls this with the results of the other jobs. It makes the same
``report_runner_ci_run`` call as ci-broker, which stays the fallback: Agent State answers a repeated end with the
same state as ``unchanged`` and another state as ``already_final``, so whichever report comes first holds. The
first report holds the stages too, so they are read from the run's jobs in the broker's shape. This job never
fails the run: a report that cannot be made is a warning, and ci-broker reports the end as before.

A job GitHub never gave a hosted runner is left to ci-broker, which runs it again on the same request
(ci-workflows #1299); an end reported here would close the request first.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from typing import Mapping, Sequence
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_state_rpc import rpc_request  # noqa: E402

OPERATIONS = ("lint", "test", "build", "ui-test", "release", "quality")
ATTEMPTS = 3
DELAY_SECONDS = 5
# With these the slowest report (the job list, then three calls that each use every attempt) ends inside the step's limit.
JOBS_TIMEOUT_SECONDS = 30
CALL_TIMEOUT_SECONDS = 15


def final_state(results: Sequence[str], cancelled: bool) -> str:
    if cancelled:
        return "cancelled"
    if "failure" in results:
        return "failed"
    return "cancelled" if "cancelled" in results else "passed"


def never_acquired(jobs: Sequence[Mapping[str, object]]) -> bool:
    """A cancelled job without a runner or a step, in a run nobody cancelled."""
    return any(job.get("conclusion") == "cancelled" and not job.get("steps") and not job.get("runner_name")
               for job in jobs)


def _conclusion(job: Mapping[str, object]) -> str:
    return {"success": "success", "skipped": "skipped", "cancelled": "cancelled"}.get(str(job.get("conclusion")), "failure")


def stages(jobs: Sequence[Mapping[str, object]], top: str, state: str) -> list[dict[str, str]]:
    """The finished stages in ci-broker's shape: from the static ``stage <op> <word>`` steps of a one-job-per-ecosystem
    workflow, or from the jobs named ``<operation> / ...`` of the other workflows. A failed lint below another top
    operation is a warning. A quality run is one stage whose verdict is the run's."""
    if top == "quality":
        verdict = {"passed": "success", "cancelled": "cancelled"}.get(state, "failure")
        return [{"name": "quality", "state": "completed", "conclusion": verdict}]
    found: dict[str, set[str]] = {}
    for job in jobs:
        name = str(job.get("name", "")).split(" / ")[0].strip()
        if name in OPERATIONS:
            found.setdefault(name, set()).add(_conclusion(job))
            continue
        steps = {str(step.get("name")): step.get("conclusion") for step in job.get("steps") or []}
        for operation in OPERATIONS:
            if steps.get(f"stage {operation} requested") != "success":
                continue
            verdict = next((conclusion for word, conclusion in
                            (("passed", "success"), ("failed", "failure"), ("skipped", "skipped"))
                            if steps.get(f"stage {operation} {word}") == "success"), None)
            if verdict == "failure" and operation == "lint" and top != "lint":
                verdict = "warning"
            if verdict is None:  # the job ended without a verdict (cancelled or crashed before it)
                verdict = "cancelled" if job.get("conclusion") == "cancelled" else "failure"
            found.setdefault(operation, set()).add(verdict)
    order = ("failure", "cancelled", "warning", "success", "skipped")
    return [{"name": name, "state": "completed", "conclusion": next(c for c in order if c in conclusions)}
            for name, conclusions in found.items()]


def run_jobs(environ: Mapping[str, str], opener=urllib.request.urlopen) -> list[dict]:
    url = (f"{environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{environ['GITHUB_REPOSITORY']}"
           f"/actions/runs/{environ['GITHUB_RUN_ID']}/jobs?filter=latest&per_page=100")
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + environ["GITHUB_TOKEN"],
                                                   "Accept": "application/vnd.github+json"})
    with opener(request, timeout=JOBS_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode())["jobs"]


def rpc(environ: Mapping[str, str], function: str, params: Mapping[str, object], opener, sleep) -> dict:
    """One Agent State call; a transport or server error is tried again."""
    request = rpc_request(environ["AGENT_STATE_SUPABASE_URL"], environ["AGENT_STATE_SUPABASE_SECRET_KEY"],
                          function, params, bearer=True)
    code = "transport"
    for attempt in range(ATTEMPTS):
        if attempt:
            sleep(DELAY_SECONDS)
        try:
            with opener(request, timeout=CALL_TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            code = f"http_{exc.code}"
            if exc.code < 500:
                break
        except (OSError, ValueError):
            code = "transport"
    return {"ok": False, "code": code}


def report(environ: Mapping[str, str], opener=urllib.request.urlopen, sleep=time.sleep) -> str:
    """Report the run's end and return the line that says what happened. Raises when it could not be reported."""
    request_id = str(uuid.UUID(environ.get("REQUEST_ID", "")))
    if not environ.get("AGENT_STATE_SUPABASE_URL") or not environ.get("AGENT_STATE_SUPABASE_SECRET_KEY"):
        raise RuntimeError("Agent State access is missing")
    jobs = run_jobs(environ, opener)
    cancelled = environ.get("RUN_CANCELLED") == "true"
    if not cancelled and never_acquired(jobs):
        return "a job never got a hosted runner: the end is left to ci-broker, which runs it again"
    # The open remote requests hold the project key of this one (it is not always the repository's name).
    answer = rpc(environ, "list_remote_runner_ci_runs", {"p_limit": 500}, opener, sleep)
    if answer.get("ok") is not True:
        raise RuntimeError(str(answer.get("code", "unknown")))
    row = next((run for run in answer["runs"] if run.get("id") == request_id), None)
    if row is None:
        return "the request is not open: it has ended already"
    project = row["project_key"]
    state = final_state(environ.get("RESULTS", "").split(), cancelled)
    if state == "failed" and row.get("cancel_requested_at"):
        state = "cancelled"
    prefix = row.get("log_prefix") or f"logs/{environ['REPOSITORY'].rsplit('/', 1)[-1]}/{request_id}/"

    def send(patch: Mapping[str, object]) -> str:
        reply = rpc(environ, "report_runner_ci_run",
                    {"p_project_key": project, "p_run": {"id": request_id, **patch}}, opener, sleep)
        return "ok" if reply.get("ok") is True else str(reply.get("code", "unknown"))

    # Agent State takes passed and failed only from a run that started
    if state in ("passed", "failed") and row.get("state") != "running":
        code = send({"state": "running", "log_prefix": prefix})
        if code == "already_final":
            return "the request has ended already"
        if code != "ok":
            raise RuntimeError(code)
    reached = stages(jobs, environ.get("OPERATION", ""), state)
    code = send({"state": state, "stage": None, "stages": reached,
                 "summary": f"{state} (reported by the workflow)", "log_prefix": prefix})
    if code == "already_final":
        return "the request has ended already"
    if code != "ok":
        raise RuntimeError(code)
    return f"reported {state} for {project} {request_id}: " + ", ".join(
        f"{stage['name']} {stage['conclusion']}" for stage in reached)


def main(environ: Mapping[str, str] = os.environ) -> int:
    try:
        print(report(environ))
    except Exception as error:  # noqa: BLE001 - never the run's verdict: ci-broker reports the end as before
        print(f"::warning::the end of the run was not reported, ci-broker will: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
