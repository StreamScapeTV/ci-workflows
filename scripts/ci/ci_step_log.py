#!/usr/bin/env python3
"""Per-step sections and a failure summary for the private CI log (ci-workflows #1280).

``run --stage S --step N -- CMD...`` runs CMD, streams its combined output to stdout (the GitHub step log)
and appends it to ``$CI_LOG`` as

    ===== S/N =====
    <output>
    ## step N result: exit=<code> duration=<seconds>s

so one section is cut by its stable header. The result is also recorded in ``$CI_LOG.steps.jsonl``.

``summary --stage S`` appends ``## failure summary`` to ``$CI_LOG``: every step that did not succeed (from the
records and, best effort, the job's own steps read with the job token) with its exit code, and for the first
failed step the last 60 lines of its captured output. The existing scrubber then runs over the whole log; the unscrubbed records file is deleted after use.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

TAIL_LINES = 60
MAX_SECTION_BYTES = 1024 * 1024


def header(stage: str, step: str) -> str:
    return f"===== {stage}/{step} ====="


def records_path(log: Path) -> Path:
    return log.with_name(log.name + ".steps.jsonl")


def run_step(stage: str, step: str, command: list, log: Path) -> int:
    started = time.monotonic()
    captured = bytearray()
    with log.open("ab") as out:
        out.write(f"\n{header(stage, step)}\n".encode())
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as error:
            message = f"cannot start step command: {error}\n".encode()
            out.write(message)
            captured += message
            code = 127
        else:
            for chunk in iter(lambda: proc.stdout.readline(), b""):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                out.write(chunk)
                out.flush()
                captured += chunk
                del captured[:-MAX_SECTION_BYTES]
            code = proc.wait()
        duration = round(time.monotonic() - started)
        if captured and not captured.endswith(b"\n"):
            out.write(b"\n")
        out.write(f"## step {step} result: exit={code} duration={duration}s\n".encode())
    tail = captured.decode(errors="replace").splitlines()[-TAIL_LINES:]
    with records_path(log).open("a") as rec:
        rec.write(json.dumps({"stage": stage, "step": step, "exit": code, "duration": duration, "tail": tail}) + "\n")
    return code


def api_steps(token: str, repository: str, run_id: str, job_id: str) -> list:
    """Best effort: [(name, conclusion)] of the job whose id is job_id; no id, no match or any failure yields []."""
    if not (token and repository and run_id and job_id):
        return []
    try:
        url = f"https://api.github.com/repos/{repository}/actions/runs/{run_id}/jobs?per_page=100"
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                       "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            jobs = json.load(response)["jobs"]
        mine = [j for j in jobs if str(j.get("id")) == str(job_id)]
        return [(s["name"], s.get("conclusion")) for s in mine[0]["steps"]] if mine else []
    except Exception:
        return []


def summarize(stage: str, log: Path, api: list) -> str:
    records = []
    path = records_path(log)
    if path.is_file():
        records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    failed = [r for r in records if r["exit"] != 0]
    lines = ["", "## failure summary", f"stage: {stage}"]
    seen = {r["step"] for r in failed}
    for r in failed:
        lines.append(f"- {r['stage']}/{r['step']}: exit={r['exit']} duration={r['duration']}s")
    for name, conclusion in api:
        if conclusion not in (None, "success", "skipped") and name not in seen:
            lines.append(f"- {stage}/{name}: conclusion={conclusion}")
    if len(lines) == 3:
        lines.append("no failed step recorded")
    if failed:
        first = failed[0]
        lines.append(f"last {len(first['tail'])} lines of {first['stage']}/{first['step']} (exit={first['exit']}):")
        lines.extend(f"  {t}" for t in first["tail"])
    return "\n".join(lines) + "\n"


def main(argv: list) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--stage", required=True)
    run.add_argument("--step", required=True)
    run.add_argument("command", nargs=argparse.REMAINDER)
    summary = sub.add_parser("summary")
    summary.add_argument("--stage", required=True)
    args = parser.parse_args(argv)
    log = Path(os.environ["CI_LOG"])
    if args.cmd == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("run needs a command after --")
        return run_step(args.stage, args.step, command, log)
    api = api_steps(os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", ""),
                    os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("CI_JOB_ID", ""))
    with log.open("a") as out:
        out.write(summarize(args.stage, log, api))
    records_path(log).unlink(missing_ok=True)  # the unscrubbed tails now live only in the log, which is scrubbed
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
