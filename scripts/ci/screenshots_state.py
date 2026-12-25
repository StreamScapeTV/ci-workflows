"""The one read and the one report of a screenshots job (Agent State NS-55.13).

``get_capture_inventory`` and ``report_capture`` of Agent State, with AGENT_STATE_URL and AGENT_STATE_KEY for the job
CI_SCREENSHOT_JOB. Nothing here prints or raises the address or the key.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

TRIES = 3


class StateError(Exception):
    """Why Agent State did not answer or refused; no address and no key in it."""


def refusal(status: int, body: bytes) -> str:
    """``code: text`` of a refused call: the code is in ``message``, the text in ``details``."""
    try:
        reply = json.loads(body)
        parts = [str(reply[name]) for name in ("message", "details") if reply.get(name)]
    except (ValueError, KeyError, AttributeError, TypeError):
        parts = []
    return ": ".join(parts) or f"HTTP {status}"


class State:
    def __init__(self, url: str, key: str, job: str) -> None:
        self.url, self.key, self.job = url.rstrip("/"), key, job

    @classmethod
    def from_env(cls, environ) -> "State | None":
        """None for a job without an id or a key (an older client): it draws and uploads as before."""
        values = [environ.get(n, "").strip() for n in ("AGENT_STATE_URL", "AGENT_STATE_KEY", "CI_SCREENSHOT_JOB")]
        return cls(*values) if all(values) else None

    def call(self, name: str, arguments: dict) -> dict:
        """Tried again after no answer or a 5xx: a repeated report gives the same answer."""
        headers = {"content-type": "application/json", "content-profile": "agent_state_api", "apikey": self.key,
                   "authorization": f"Bearer {self.key}"}
        body = json.dumps(arguments).encode()
        for attempt in range(1, TRIES + 1):
            try:
                request = urllib.request.Request(f"{self.url}/rpc/{name}", data=body, headers=headers, method="POST")
                with urllib.request.urlopen(request, timeout=60) as reply:
                    return json.loads(reply.read())
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == TRIES:
                    raise StateError(f"{name}: {refusal(error.code, error.read())}") from None
            except (OSError, ValueError) as error:  # URLError is an OSError; its text may hold the address
                if attempt == TRIES:
                    raise StateError(f"{name}: no answer ({type(error).__name__})") from None
            time.sleep(attempt)

    def inventory(self) -> dict:
        return self.call("get_capture_inventory", {"p_job": self.job})

    def report(self, result: dict) -> dict:
        return self.call("report_capture", {"p_job": self.job, "p_result": result})
