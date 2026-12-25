#!/usr/bin/env python3
"""Copy chosen GitHub secrets into the Agent State vault (.github/workflows/vault-sync.yml).

check   reads VAULT_SYNC_NAMES (the dispatch input, a comma list of secret names) and VAULT_SYNC_ALLOWED (the workflow's
        allow-list). Any name not in the allow-list refuses the whole run before a secret is read. Writes
        ``names=,A,B,`` to GITHUB_OUTPUT, so a step can test ``contains(..., ',A,')`` exactly.
set N   reads the value of secret N from VAULT_VALUE and calls set_vault_secret (agent_state_api) at AGENT_STATE_URL with
        AGENT_STATE_KEY. The value and the key are masked first; neither is ever printed, nor passed on a command line.
        Prints only the name and Agent State's result (created or replaced). With VAULT_KEEP_EXISTING=1 it writes only when
        list_vault_secret_names says the vault does not hold the name yet; a list that cannot be read refuses too.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,99}$")


def parse_names(raw: str, allowed: str) -> list[str]:
    """The requested names, trimmed and deduplicated in order; ValueError names every refused one (names are no secrets)."""
    allow = {a.strip() for a in (allowed or "").split(",") if a.strip()}
    names: list[str] = []
    for part in (raw or "").split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    if not names:
        raise ValueError("no secret name given")
    refused = [n for n in names if not NAME.match(n) or n not in allow]
    if refused:
        raise ValueError("not in the allow-list: " + ", ".join(refused) + " (allowed: " + ", ".join(sorted(allow)) + ")")
    return names


def mask_lines(*values: str) -> list[str]:
    """The ::add-mask:: commands for each value, its JSON-escaped form and each of their lines (a mask matches one line)."""
    out: list[str] = []
    for value in values:
        if not value:
            continue
        forms = [value, json.dumps(value)[1:-1]]
        for form in forms:
            for piece in [form, *form.splitlines()]:
                piece = piece.strip()
                if piece and "\n" not in piece and "\r" not in piece:
                    command = "::add-mask::" + piece.replace("%", "%25")
                    if command not in out:
                        out.append(command)
    return out


def rpc(url: str, key: str, name: str, args: dict, opener=urllib.request.urlopen):
    """One PostgREST call on agent_state_api (as quality_runs.rpc). An error never carries the request body."""
    request = urllib.request.Request(f"{url.rstrip('/')}/rpc/{name}", data=json.dumps(args).encode(), method="POST",
                                     headers={"content-type": "application/json", "content-profile": "agent_state_api",
                                              "apikey": key, "authorization": f"Bearer {key}"})
    try:
        with opener(request, timeout=60) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read().decode("utf-8", errors="replace") or "{}")
        except ValueError:
            body = {}
        code = body.get("code", "") if isinstance(body, dict) else ""
        message = body.get("message", "") if isinstance(body, dict) else ""
        raise RuntimeError(f"{name}: HTTP {error.code} {code} {message}".strip()) from None
    except (urllib.error.URLError, OSError) as error:
        raise RuntimeError(f"{name}: Agent State not reachable ({type(error).__name__})") from None
    return json.loads(raw) if raw else None


def is_set(url: str, key: str, name: str, opener=urllib.request.urlopen) -> bool:
    """Whether the vault holds ``name``, by the names list alone (no value is read). RuntimeError when it cannot be told."""
    try:
        rows = rpc(url, key, "list_vault_secret_names", {"p_actor": "owner"}, opener)
    except ValueError:
        rows = None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("name"), str)
                                             and isinstance(r.get("set"), bool) for r in rows):
        raise RuntimeError("list_vault_secret_names: the reply cannot be read")
    return any(r["name"] == name and r["set"] for r in rows)


def check(env: dict) -> int:
    try:
        names = parse_names(env.get("VAULT_SYNC_NAMES", ""), env.get("VAULT_SYNC_ALLOWED", ""))
    except ValueError as error:
        print(f"vault-sync: refused, {error}", file=sys.stderr)
        return 1
    output = env.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("names=," + ",".join(names) + ",\n")
    print("vault-sync: will copy " + ", ".join(names))
    return 0


def set_secret(name: str, env: dict, opener=urllib.request.urlopen, out=sys.stdout) -> int:
    value, key, url = env.get("VAULT_VALUE", ""), env.get("AGENT_STATE_KEY", ""), env.get("AGENT_STATE_URL", "")
    for line in mask_lines(value, key):
        print(line, file=out, flush=True)
    if not NAME.match(name or ""):
        print("vault-sync: invalid secret name", file=sys.stderr)
        return 1
    if not value:
        print(f"vault-sync: {name} is not set in this repository or its organization; nothing copied", file=sys.stderr)
        return 1
    if not url or not key:
        print("vault-sync: AGENT_STATE_URL or AGENT_STATE_KEY is not set", file=sys.stderr)
        return 1
    run = env.get("GITHUB_REPOSITORY", "GitHub") + " vault-sync " + env.get("GITHUB_RUN_ID", "")
    try:
        if env.get("VAULT_KEEP_EXISTING") == "1" and is_set(url, key, name, opener):
            print(f"vault-sync: {name} is already set in the vault and is not replaced without the owner's approval; "
                  "nothing written", file=sys.stderr)
            return 1
        reply = rpc(url, key, "set_vault_secret",
                    {"p_name": name, "p_value": value, "p_actor": "owner", "p_description": f"copied from {run.strip()}"}, opener)
    except RuntimeError as error:
        print(f"vault-sync: {name} not copied, {error}", file=sys.stderr)
        return 1
    result = reply.get("result") if isinstance(reply, dict) else None
    print(f"vault-sync: {name} {result or 'stored'}", file=out)
    return 0


def main(argv: list[str]) -> int:
    if argv[1:2] == ["check"]:
        return check(dict(os.environ))
    if argv[1:2] == ["set"] and len(argv) == 3:
        return set_secret(argv[2], dict(os.environ))
    print("usage: vault_sync.py check | set NAME", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
