#!/usr/bin/env python3
"""The quality runs Agent State records (docs/convention-ci.md, "Quality stage"): ``.quality/report.json`` and its sending.

``quality_sarif.py finish`` calls :func:`write_report` after it wrote the SARIF files: ``report.json`` is a list of
``{"analyzer", "run"}``, one per analyzer that ran, where ``run`` is exactly the ``p_run`` document of Agent State's
``report_quality_run``. This is the one converter from SARIF to that document: agent-client sends the file as written
(it only sets what it decides itself: the job, branch, head, complete after the job's exit, and redaction), and the
quality stage on GitHub sends it with ``send``.

The run id is ``sha256("quality:<job>:<analyzer>:repository")`` as a UUID, so a resend is a repeat Agent State ignores.
Branch, head and job come from ``CI_QUALITY_BRANCH``, ``CI_QUALITY_HEAD`` and ``CI_QUALITY_JOB`` (else the branch and
head of the project folder); ``CI_QUALITY_STARTED_AT`` is when the analyzers started.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import unquote, urlsplit

SCOPE = "repository"
MAX_FINDINGS = 5000  # valid_quality_run takes at most this many; a run cut to it is not complete
RULE_BYTES, MESSAGE_BYTES, PATH_BYTES = 256, 1024, 1024
SEVERITIES = ["critical", "high", "medium", "low", "info"]
LEVELS = {"error": "high", "warning": "medium", "note": "low", "none": "info"}
# Linters whose SARIF marks every rule `error`: a style rule of theirs is medium; only the rules named here stay high
# (ruff: syntax and I/O errors, invalid comparisons, statement errors, undefined names, pylint errors).
STYLE_LINTERS = {"ruff": re.compile(r"^(E9|F63|F7|F82|PLE)")}
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
SHA = re.compile(r"^[0-9a-f]{40}$")


def run_id(job: str, analyzer: str, scope: str = SCOPE) -> str:
    """A UUID made from the job and the analyzer (the same as agent-client's runId)."""
    h = hashlib.sha256(f"quality:{job}:{analyzer}:{scope}".encode()).hexdigest()
    variant = format(8 | (int(h[16], 16) & 3), "x")
    return f"{h[0:8]}-{h[8:12]}-8{h[13:16]}-{variant}{h[17:20]}-{h[20:32]}"


def head_bytes(text: str, limit: int) -> str:
    return text.encode()[:limit].decode("utf-8", errors="ignore")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def severity_of(analyzer: str, result: dict, rule: dict | None) -> str:
    """A CVSS-like ``security-severity`` decides first; else the level of the result or its rule (none: medium)."""
    props, rule = result.get("properties") or {}, rule or {}
    try:
        score = float(props.get("security-severity", (rule.get("properties") or {}).get("security-severity")))
    except (TypeError, ValueError):
        score = 0.0
    if score > 0:
        return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"
    level = result.get("level") or (rule.get("defaultConfiguration") or {}).get("level")
    severity = LEVELS.get(level, "medium")
    serious = STYLE_LINTERS.get(analyzer)
    if serious and severity == "high" and not serious.match(str(result.get("ruleId") or rule.get("id") or "")):
        return "medium"
    return severity


def _text(message) -> str | None:
    return (message.get("text") or message.get("markdown")) if isinstance(message, dict) else None


def message_of(result: dict, rule: dict | None) -> str:
    """The result's text, or the rule's message string with its arguments, or the rule's description; flattened, cut."""
    rule, message = rule or {}, result.get("message") or {}
    raw = _text(message)
    if raw is None:
        named = _text((rule.get("messageStrings") or {}).get(message.get("id")))
        args = message.get("arguments") or []
        if named is not None:
            raw = re.sub(r"\{(\d+)\}", lambda m: str(args[int(m[1])]) if int(m[1]) < len(args) else "", named)
    raw = raw if raw is not None else _text(rule.get("shortDescription")) or result.get("ruleId") or "finding"
    return head_bytes(re.sub(r"\s+", " ", str(raw)).strip(), MESSAGE_BYTES) or "finding"


def _local(uri: str, base: str | None) -> str | None:
    """A file path from a URI: absolute, or joined to its base; None for a URI that names no file."""
    if uri.lower().startswith("file:"):
        return unquote(urlsplit(uri).path)
    if re.match(r"^[a-z][a-z0-9+.-]*:", uri, re.I):
        return None
    path = unquote(uri)
    return path if posixpath.isabs(path) or not base else posixpath.join(base, path)


def path_of(location: dict | None, bases: dict | None, root: Path) -> str | None:
    """The path of a location relative to the project folder, with forward slashes; None outside it or for no file."""
    uri = (location or {}).get("uri")
    if not uri:
        return None
    base_uri = ((bases or {}).get(location.get("uriBaseId")) or {}).get("uri")
    path = _local(str(uri), _local(str(base_uri), None) if base_uri else None)
    if path is None:
        return None
    if posixpath.isabs(path):
        real, top = os.path.realpath(path), os.path.realpath(root)
        if real != top and not real.startswith(top.rstrip(os.sep) + os.sep):
            return None
        path = os.path.relpath(real, top).replace(os.sep, "/")
    path = posixpath.normpath(path)
    if path in (".", "") or path == ".." or path.startswith("../"):
        return None
    return head_bytes(path, PATH_BYTES)


def _rule(run: dict, result: dict) -> dict | None:
    rules = ((run.get("tool") or {}).get("driver") or {}).get("rules") or []
    index = (result.get("rule") or {}).get("index", result.get("ruleIndex"))
    if isinstance(index, int) and 0 <= index < len(rules):
        return rules[index]
    wanted = result.get("ruleId") or (result.get("rule") or {}).get("id")
    return next((r for r in rules if r.get("id") == wanted), None)


def finding_of(analyzer: str, result: dict, run: dict, root: Path) -> dict:
    rule = _rule(run, result)
    at = ((result.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
    line = (at.get("region") or {}).get("startLine")
    name = result.get("ruleId") or (result.get("rule") or {}).get("id") or (rule or {}).get("id") or "unknown"
    found = {"rule": head_bytes(str(name), RULE_BYTES) or "unknown",
             "file": path_of(at.get("artifactLocation"), run.get("originalUriBaseIds"), root),
             "line": line if isinstance(line, int) and not isinstance(line, bool) and line > 0 else None,
             "severity": severity_of(analyzer, result, rule), "message": message_of(result, rule)}
    return {k: v for k, v in found.items() if v is not None}


def read_sarif(analyzer: str, sarif: dict, root: Path) -> dict:
    """{tool, version, findings} of one SARIF log, the findings worst first; a log with no runs raises ValueError."""
    if not isinstance(sarif, dict) or not isinstance(sarif.get("runs"), list):
        raise ValueError("not a SARIF document: it has no runs")
    driver = (((sarif["runs"] or [{}])[0] or {}).get("tool") or {}).get("driver") or {}
    findings = [finding_of(analyzer, r, run, root) for run in sarif["runs"] for r in run.get("results") or []
                if r.get("kind") in (None, "fail")]
    findings.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    return {"tool": driver.get("name"), "version": driver.get("semanticVersion") or driver.get("version"),
            "findings": findings}


def run_document(entry: dict, read: dict | None, facts: dict) -> dict:
    """The p_run of one analyzer. ``facts``: job, branch, head, observed_at, finished_at, ok (the stage did not fail)."""
    findings = (read or {}).get("findings") or []
    complete = bool(facts["ok"] and read is not None and entry.get("complete") and len(findings) <= MAX_FINDINGS)
    metrics = {"tool": (read or {}).get("tool"), "version": entry.get("version") or (read or {}).get("version"),
               "findings": len(findings), "severity": {s: sum(f["severity"] == s for f in findings) for s in SEVERITIES},
               "unread": None if read is not None else True}
    return {"id": run_id(facts["job"] or "", entry["name"]), "analyzer": entry["name"], "scope": SCOPE,
            "branch": facts["branch"], "head": facts["head"],
            "job": facts["job"] if UUID.match(facts["job"] or "") else None,
            "outcome": "passed" if complete else "failed", "complete": complete,
            "observed_at": facts["observed_at"], "finished_at": facts["finished_at"],
            "metrics": {k: v for k, v in metrics.items() if v is not None}, "findings": findings[:MAX_FINDINGS]}


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def facts_of(root: Path, ok: bool) -> dict:
    """Job, branch, head and times from the environment, else from the project folder (a detached head has no branch)."""
    env = os.environ
    branch = env.get("CI_QUALITY_BRANCH") or _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    head = env.get("CI_QUALITY_HEAD") or _git(root, "rev-parse", "HEAD")
    finished = now_iso()
    return {"job": env.get("CI_QUALITY_JOB") or None, "branch": branch or None, "head": head if SHA.match(head or "") else None,
            "observed_at": env.get("CI_QUALITY_STARTED_AT") or finished, "finished_at": finished, "ok": ok}


def write_report(out: Path, root: Path, analyzers: list[dict], ok: bool) -> list[dict]:
    """report.json from summary.json's analyzers (those that ran) and their SARIF files; ``ok``: no analyzer failed."""
    facts, documents = facts_of(root, ok), []
    for entry in (a for a in analyzers if a.get("ran")):
        try:
            read = read_sarif(entry["name"], json.loads((out / entry["sarif"]).read_text(encoding="utf-8")), root)
        except (TypeError, OSError, ValueError):
            read = None
        documents.append({"analyzer": entry["name"], "run": run_document(entry, read, facts)})
    (out / "report.json").write_text(json.dumps(documents, indent=1) + "\n", encoding="utf-8")
    return documents


# ===== send: the quality stage on GitHub posts report.json to Agent State, as agent-client does.

def rpc(url: str, key: str, name: str, args: dict, opener=urllib.request.urlopen):
    """One PostgREST call on agent_state_api (agent-client lib/core/rpc.mjs); an HTTP error raises RuntimeError."""
    request = urllib.request.Request(f"{url.rstrip('/')}/rpc/{name}", data=json.dumps(args).encode(), method="POST",
                                     headers={"content-type": "application/json", "content-profile": "agent_state_api",
                                              "apikey": key, "authorization": f"Bearer {key}"})
    try:
        with opener(request, timeout=60) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"{name}: HTTP {error.code} {body}") from None
    except (urllib.error.URLError, OSError) as error:
        raise RuntimeError(f"{name}: Agent State not reachable ({type(error).__name__})") from None
    return json.loads(raw) if raw else None


def send(report: Path, job: str, stage_ok: bool, url: str, key: str, opener=urllib.request.urlopen) -> int:
    """Posts every run of report.json for the Agent State job ``job``: its project, branch and commit are the job's."""
    if not UUID.match(job or ""):
        print(f"quality: request {job!r} is no Agent State job; nothing is reported")
        return 0
    if not url or not key:
        print("quality: AGENT_STATE_URL or AGENT_STATE_KEY is not set", file=sys.stderr)
        return 1
    try:
        found = rpc(url, key, "get_job", {"p_job_id": job, "p_actor": "owner"}, opener)
        sent = 0
        for item in json.loads(report.read_text(encoding="utf-8")):
            doc = dict(item["run"], job=job, id=run_id(job, item["analyzer"]), branch=found["branch"],
                       head=found["head_sha"] if SHA.match(found.get("head_sha") or "") else item["run"].get("head"))
            if not stage_ok:
                doc.update(complete=False, outcome="failed")
            reply = rpc(url, key, "report_quality_run", {"p_project": found["project"], "p_run": doc}, opener)
            sent += 1
            print(f"quality: {item['analyzer']}: {len(doc['findings'])} findings sent"
                  f"{' (a repeat)' if (reply or {}).get('repeat') else ''}")
    except RuntimeError as error:
        print(f"quality: {error}", file=sys.stderr)
        return 1
    print(f"quality: {sent} runs reported to Agent State")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    post = sub.add_parser("send", help="post report.json to Agent State (AGENT_STATE_URL, AGENT_STATE_KEY)")
    post.add_argument("--report", required=True, type=Path)
    post.add_argument("--job", required=True, help="the Agent State job id (the request id of the stage)")
    post.add_argument("--stage-result", default="passed", help="passed, failed or skipped: the stage script's result")
    args = parser.parse_args(argv)
    return send(args.report, args.job, args.stage_result == "passed", os.environ.get("AGENT_STATE_URL", ""),
                os.environ.get("AGENT_STATE_KEY", ""))


if __name__ == "__main__":
    sys.exit(main())
