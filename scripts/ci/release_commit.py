#!/usr/bin/env python3
"""A hosted release preparation tells Agent State the commit it tagged (record_release_commit, Agent State NS-30.3, NS-30.7).

Env: AGENT_STATE_URL, AGENT_STATE_KEY, REQUEST_ID (the Agent State job), COMMIT (what prepare-push.sh tagged and pushed).
The tag is pushed by now and a second preparation would be refused, so a call that fails warns and never fails the run."""
from __future__ import annotations

import os
import sys

from quality_runs import SHA, UUID, rpc


def main(env=os.environ, opener=None) -> int:
    job, commit = env.get("REQUEST_ID", ""), env.get("COMMIT", "")
    url, key = env.get("AGENT_STATE_URL", ""), env.get("AGENT_STATE_KEY", "")
    if not UUID.match(job):
        print("release commit: the request is no Agent State job; nothing is recorded")
        return 0
    try:
        if not SHA.match(commit) or not url or not key:
            raise RuntimeError("no commit, AGENT_STATE_URL or AGENT_STATE_KEY")
        rpc(url, key, "record_release_commit", {"p_job_id": job, "p_machine": "github", "p_commit": commit},
            *([opener] if opener else []))
    except (RuntimeError, ValueError) as error:
        print(f"::warning::the release commit {commit} is not recorded in Agent State: {error}", file=sys.stderr)
        return 0
    print(f"release commit {commit} is recorded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
