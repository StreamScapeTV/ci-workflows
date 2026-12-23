#!/usr/bin/env python3
"""Generic quality entry per language family (swift, kotlin): run the analyzers, normalize, write the report.

One script, no per-repository quality script (owner, 2 Dec 2026). It runs the same way on a developer or
agent machine (``quality_report.py run --family swift --source .``) and inside the reusable workflow.

* Analyzers: kotlin = Detekt (SARIF) + PMD CPD; swift = SwiftLint (JSON) + PMD CPD + Periphery (JSON, only
  where the binary exists). Raw XML, JSON and SARIF stay in ``--out`` (the workflow puts them in S3).
* Normalization: report contract v1 (``schemaVersion`` 1): tool versions, config hash, scope, branch, exact
  commit, request id, counts, findings with fingerprints, ``complete`` / ``partial`` / ``error`` per tool.
* Report-only: findings never fail the run. A tool that could not run (``error``) does.
* ``upload`` (ci-workflows #1291) sends the report to Agent State with ``agent_api.upload_quality_report`` through the
  Agent State access the CI already has (``AGENT_STATE_SUPABASE_URL`` + ``AGENT_STATE_SUPABASE_SECRET_KEY``); there is
  no quality-specific token or secret. A failed upload exits 1.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_stage  # noqa: E402
import quality_architecture  # noqa: E402
from agent_state_rpc import rpc_request  # noqa: E402

SCHEMA_VERSION = 1
FAMILIES = ("swift", "kotlin")
# Pinned analyzer versions (the versions the workflow images and the docs name); a different installed
# version is recorded in the report, never silently accepted as the pinned one.
PINNED = {"detekt": "1.23.8", "pmd": "7.9.0", "swiftlint": "0.58.2", "periphery": "3.0.1"}
CPD_MIN_TOKENS = 100
EXCLUDES = (
    "**/build/**", "**/.build/**", "**/DerivedData/**", "**/Pods/**", "**/Carthage/**", "**/.gradle/**",
    "**/node_modules/**", "**/generated/**", "**/Generated/**", "**/*.generated.*", "**/vendor/**",
    "**/Vendor/**", "**/ThirdParty/**", "**/third_party/**", "**/fixtures/**", "**/Fixtures/**",
    "**/__Snapshots__/**", "**/*Tests/**", "**/test/**", "**/androidTest/**",
)
SEVERITIES = ("error", "warning", "info")


class QualityError(Exception):
    """A tool failure (never a finding)."""


def fingerprint(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


def _norm_message(message: str) -> str:
    return re.sub(r"\d+", "N", " ".join(message.split()))


def _rel(path: str, root: Path | None) -> str:
    if root is not None:
        try:
            return str(Path(path).resolve().relative_to(root.resolve()))
        except (ValueError, OSError):
            pass
    return path.removeprefix("file://").lstrip("/") if path.startswith("file://") else path


def _severity(value: str) -> str:
    value = (value or "").lower()
    if value in ("error", "critical", "blocker", "major"):
        return "error"
    if value in ("info", "note", "none", "minor", "style"):
        return "info"
    return "warning"


def _finding(tool, rule, severity, message, path, line, end_line=None, locations=None, key=""):
    path = path or ""
    return {
        "tool": tool, "rule": rule, "severity": _severity(severity), "message": message,
        "path": path, "line": line, "endLine": end_line if end_line is not None else line,
        "locations": locations or [{"path": path, "line": line, "endLine": end_line if end_line is not None else line}],
        "fingerprint": fingerprint(tool, rule, key or path, _norm_message(message)),
    }


def result(tool, version, status, findings, note=""):
    if status not in ("complete", "partial", "error"):
        raise ValueError(status)
    item = {"name": tool, "version": version, "status": status, "findingCount": len(findings)}
    if note:
        item["note"] = note
    return {"tool": item, "findings": findings}


def with_occurrences(findings: list[dict]) -> list[dict]:
    """Two equal findings of one file stay two (fingerprint + occurrence index), stable across line moves."""
    seen: dict[str, int] = {}
    for item in findings:
        base = item["fingerprint"]
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            item["fingerprint"] = fingerprint(base, str(seen[base]))
    return findings


def parse_cpd_xml(text: str, version: str, root: Path | None = None) -> dict:
    """PMD CPD XML: one ``<duplication>`` per clone group with two or more ``<file>`` locations."""
    try:
        tree = ET.fromstring(text)
    except ET.ParseError as error:
        return result("cpd", version, "error", [], f"unreadable CPD XML: {error}")
    findings = []
    for group in tree.iter("duplication"):
        lines, tokens = group.get("lines", "0"), group.get("tokens", "0")
        locations = []
        for file in group.findall("file"):
            start = int(file.get("line", "0"))
            end = file.get("endline")
            locations.append({"path": _rel(file.get("path", ""), root), "line": start,
                              "endLine": int(end) if end else start + int(lines) - 1})
        fragment = " ".join((group.findtext("codefragment") or "").split())
        locations.sort(key=lambda item: (item["path"], item["line"]))
        if not locations:
            continue
        first = locations[0]
        key = fingerprint(hashlib.sha256(fragment.encode()).hexdigest(), *sorted({x["path"] for x in locations}))
        item = _finding("cpd", "duplicated-code", "warning",
                        f"{lines} duplicated lines ({tokens} tokens) in {len(locations)} locations",
                        first["path"], first["line"], first["endLine"], locations, key)
        findings.append(item)
    errors = [f"{e.get('filename', '?')}: {e.get('msg', '')}" for e in tree.iter("error")]
    if errors:
        return result("cpd", version, "partial", with_occurrences(findings), f"{len(errors)} file(s) not parsed: {errors[0]}")
    return result("cpd", version, "complete", with_occurrences(findings))


def parse_swiftlint_json(text: str, version: str, root: Path | None = None) -> dict:
    try:
        data = json.loads(text)
        assert isinstance(data, list)
    except (ValueError, AssertionError):
        return result("swiftlint", version, "error", [], "SwiftLint did not print a JSON array")
    findings = [_finding("swiftlint", str(v.get("rule_id", "")), v.get("severity", "warning"), str(v.get("reason", "")),
                         _rel(str(v.get("file", "")), root), int(v.get("line") or 1)) for v in data if isinstance(v, dict)]
    return result("swiftlint", version, "complete", with_occurrences(findings))


def parse_detekt_sarif(text: str, version: str, root: Path | None = None) -> dict:
    try:
        runs = json.loads(text)["runs"]
    except (ValueError, KeyError, TypeError):
        return result("detekt", version, "error", [], "Detekt report is not SARIF")
    findings, partial = [], []
    for run in runs:
        for invocation in run.get("invocations", []):
            if invocation.get("executionSuccessful") is False:
                partial.append("detekt reported an unsuccessful execution")
        for r in run.get("results", []):
            place = (r.get("locations") or [{}])[0].get("physicalLocation", {})
            region = place.get("region", {})
            start = int(region.get("startLine") or 1)
            findings.append(_finding("detekt", str(r.get("ruleId", "")), r.get("level", "warning"),
                                     str(r.get("message", {}).get("text", "")),
                                     _rel(place.get("artifactLocation", {}).get("uri", ""), root), start,
                                     int(region.get("endLine") or start)))
    if partial:
        return result("detekt", version, "partial", with_occurrences(findings), partial[0])
    return result("detekt", version, "complete", with_occurrences(findings))


def parse_periphery_json(text: str, version: str, root: Path | None = None) -> dict:
    try:
        data = json.loads(text)
        assert isinstance(data, list)
    except (ValueError, AssertionError):
        return result("periphery", version, "error", [], "Periphery did not print a JSON array")
    findings = []
    for entry in data:
        location = str(entry.get("location", ""))
        match = re.match(r"(.*?):(\d+)(?::\d+)?$", location)
        path, line = (_rel(match.group(1), root), int(match.group(2))) if match else (location, 1)
        hints = ",".join(entry.get("hints", [])) or "unused"
        findings.append(_finding("periphery", hints, "warning", f"{entry.get('kind', 'declaration')} "
                                 f"{entry.get('name', '')} is {hints}", path, line, key=f"{path}:{entry.get('name', '')}"))
    return result("periphery", version, "complete", with_occurrences(findings))


def build_report(*, family, project, repository, branch, commit, request_id, scope, config_hash, outcomes) -> dict:
    findings = [f for outcome in outcomes for f in outcome["findings"]]
    tools = [outcome["tool"] for outcome in outcomes]
    by_severity = {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}
    return {
        "schemaVersion": SCHEMA_VERSION, "family": family, "project": project, "repository": repository,
        "branch": branch, "commit": commit, "requestId": request_id, "scope": scope, "configHash": config_hash,
        "tools": tools, "complete": all(t["status"] == "complete" for t in tools),
        "counts": {"total": len(findings), "bySeverity": by_severity,
                   "byTool": {t["name"]: t["findingCount"] for t in tools}},
        "findings": findings,
    }


def config_hash(source: Path, family: str) -> str:
    names = {"swift": [".swiftlint.yml"], "kotlin": ["detekt.yml", "config/detekt/detekt.yml"]}[family]
    digest = hashlib.sha256()
    digest.update(json.dumps({"pinned": PINNED, "excludes": EXCLUDES, "cpdMinTokens": CPD_MIN_TOKENS}, sort_keys=True).encode())
    for name in names:
        path = source / name
        if path.is_file():
            digest.update(name.encode() + path.read_bytes())
    return digest.hexdigest()


def _run(argv, cwd: Path, ok_codes=(0,), out_file: Path | None = None) -> tuple[bool, str, str]:
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    except OSError as error:
        return False, "", f"{argv[0]}: {error}"
    if out_file is not None and done.stdout:
        out_file.write_text(done.stdout, encoding="utf-8")
    return done.returncode in ok_codes, done.stdout, done.stderr.strip()[-500:] or f"exit {done.returncode}"


def _version(argv, cwd: Path, marker: str | None = None) -> str:
    """The tool's version line: the last line it prints, or, with ``marker``, the first line that contains it (PMD prints
    a banner and the Java version around its own line)."""
    ok, out, _ = _run(argv, cwd)
    lines = [line.strip() for line in out.splitlines() if line.strip()] if ok else []
    if marker is not None:
        lines = [line for line in lines if marker in line][:1]
    return lines[-1] if lines else "unknown"


def run_cpd(source: Path, out: Path, language: str) -> dict:
    version = _version(["pmd", "--version"], source, marker="PMD")
    if shutil.which("pmd") is None:
        return result("cpd", version, "error", [], "pmd is not installed")
    raw = out / "cpd.xml"
    argv = ["pmd", "cpd", "--language", language, "--minimum-tokens", str(CPD_MIN_TOKENS), "--dir", ".",
            "--format", "xml", "--no-fail-on-violation", "--no-fail-on-error"]
    for pattern in EXCLUDES:
        argv += ["--exclude", pattern]
    ok, stdout, error = _run(argv, source, ok_codes=(0, 4), out_file=raw)
    return parse_cpd_xml(stdout, version, source) if ok else result("cpd", version, "error", [], error)


def run_swiftlint(source: Path, out: Path) -> dict:
    version = _version(["swiftlint", "version"], source)
    ok, stdout, error = _run(["swiftlint", "lint", "--reporter", "json", "--quiet"], source, ok_codes=(0, 2), out_file=out / "swiftlint.json")
    return parse_swiftlint_json(stdout, version, source) if ok else result("swiftlint", version, "error", [], error)


def run_detekt(source: Path, out: Path) -> dict:
    version = _version(["detekt-cli", "--version"], source)
    raw = out / "detekt.sarif"
    argv = ["detekt-cli", "--input", ".", "--build-upon-default-config", "--report", f"sarif:{raw}",
            "--excludes", ",".join(EXCLUDES)]
    config = next((p for p in ("detekt.yml", "config/detekt/detekt.yml") if (source / p).is_file()), None)
    if config:
        argv += ["--config", config]
    ok, _, error = _run(argv, source, ok_codes=(0, 2))
    if not ok or not raw.is_file():
        return result("detekt", version, "error", [], error)
    return parse_detekt_sarif(raw.read_text(encoding="utf-8"), version, source)


def run_periphery(source: Path, out: Path) -> dict | None:
    if shutil.which("periphery") is None:
        return None  # "where the toolchain exists": not installed means not part of this report
    version = _version(["periphery", "version"], source)
    ok, stdout, error = _run(["periphery", "scan", "--format", "json", "--quiet"], source, out_file=out / "periphery.json")
    return parse_periphery_json(stdout, version, source) if ok else result("periphery", version, "error", [], error)


def analyze(family: str, source: Path, out: Path) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    if family == "swift":
        outcomes = [run_swiftlint(source, out) if ci_stage.lint_enabled() else None,
                    run_cpd(source, out, "swift"), run_periphery(source, out)]
    else:
        outcomes = [run_detekt(source, out) if ci_stage.lint_enabled() else None, run_cpd(source, out, "kotlin")]
    return [o for o in outcomes if o is not None]


def git_value(source: Path, *args: str) -> str:
    ok, out, _ = _run(["git", *args], source)
    return out.strip() if ok else ""


SEVERITY_TO_STATE = {"error": "high", "warning": "medium", "info": "info"}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
UPLOAD_RETRY_CODES = {"ci_mismatch"}  # the CI request is not terminal yet: wait up to ~10 min
UPLOAD_ATTEMPTS = 30
UPLOAD_DELAY_SECONDS = 20


class UploadError(Exception):
    pass


def _token(value: str, default: str, limit: int) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]", "-", value or "").strip("-.")[:limit]
    return value if re.match(r"^[A-Za-z0-9]", value) else default


def _state_location(loc: dict) -> dict | None:
    path = loc.get("path") or ""
    if not path or path.startswith("/") or re.search(r"(^[A-Za-z]:|(^|/)\.\.?(/|$)|//|\\|:)", path):
        return None
    start = max(int(loc.get("line") or 1), 1)
    end = max(int(loc.get("endLine") or start), start)
    return {"path": path[:512], "start_line": start, "end_line": end, "symbol": "", "module": "root"}


def to_agent_state(report: dict, raw_sha256: str, artifact_name: str = "report.json") -> dict:
    """Map the normalized report to the Agent State quality report contract v1 (agent-state-supabase)."""
    coverage = hashlib.sha256(json.dumps(report["scope"], sort_keys=True).encode()).hexdigest()
    by_tool: dict[str, list[dict]] = {}
    for finding in report["findings"]:
        by_tool.setdefault(finding["tool"], []).append(finding)
    tools = []
    for tool in report["tools"]:
        findings = []
        for item in by_tool.get(tool["name"], []):
            locations, seen = [], set()
            for loc in item["locations"]:
                mapped = _state_location(loc)
                key = json.dumps(mapped, sort_keys=True)
                if mapped and key not in seen:
                    seen.add(key)
                    locations.append(mapped)
            if not locations:
                locations = [{"path": "unknown", "start_line": 1, "end_line": 1, "symbol": "", "module": "root"}]
            identity = f"{item['tool']}|{item['rule']}|{item['fingerprint']}"
            findings.append({
                "rule": _token(item["rule"], "rule", 128), "origin": "deterministic",
                "fingerprint": hashlib.sha256(identity.encode()).hexdigest(), "identity": identity,
                "category": "duplication" if item["tool"] == "cpd" else "static-analysis",
                "severity": SEVERITY_TO_STATE[item["severity"]], "title": (item["message"] or item["rule"])[:256] or "finding",
                "summary": (item["message"] or "")[:1024], "module": "root", "affected_modules": [],
                "locations": locations[:64], "evidence": "", "measured_values": {}})
        status = tool["status"]
        tools.append({
            "analyzer": _token(tool["name"], "analyzer", 64), "scope": "production", "version": str(tool["version"])[:128] or "unknown",
            "config_sha256": report["configHash"], "coverage_sha256": coverage, "fingerprint_version": 1,
            "outcome": "failed" if status == "error" else "passed", "complete": status == "complete",
            "error_code": "tool_error" if status == "error" else None,
            "findings": findings, "metrics": []})
    return {"schema_version": 1, "project_key": report["project"], "run_id": report["requestId"],
            "branch": report["branch"], "head_sha": report["commit"],
            "artifact": {"name": artifact_name, "sha256": raw_sha256}, "tools": tools}


def upload_report(report_path: Path, environ, opener=urllib.request.urlopen, sleep=time.sleep) -> str:
    url, key = environ.get("AGENT_STATE_SUPABASE_URL", ""), environ.get("AGENT_STATE_SUPABASE_SECRET_KEY", "")
    if not url or not key:
        raise UploadError("Agent State access is missing")
    raw = report_path.read_bytes()
    report = json.loads(raw)
    if not UUID_RE.match(report.get("requestId", "")):
        raise UploadError("the report has no CI request id (uuid)")
    payload = to_agent_state(report, hashlib.sha256(raw).hexdigest(), report_path.name)
    params = {"p_project_key": report["project"], "p_branch": report["branch"], "p_commit": report["commit"],
              "p_ci_request_id": report["requestId"], "p_report": payload}
    code = "unknown"
    for attempt in range(UPLOAD_ATTEMPTS):
        request = rpc_request(url, key, "upload_quality_report", params, bearer=True)
        try:
            with opener(request, timeout=60) as response:
                answer = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            raise UploadError(f"http_{exc.code}") from None
        except (OSError, ValueError):
            raise UploadError("transport") from None
        code = answer.get("code", "unknown") if isinstance(answer, dict) else "invalid_response"
        if isinstance(answer, dict) and answer.get("ok") is True:
            return code
        if code in UPLOAD_RETRY_CODES and attempt + 1 < UPLOAD_ATTEMPTS:
            sleep(UPLOAD_DELAY_SECONDS)
            continue
        break
    raise UploadError(code)


def main(argv=None, environ=os.environ, analyzer=analyze) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--family", required=True, choices=FAMILIES)
    run.add_argument("--source", default=".")
    run.add_argument("--out", default="quality-out")
    run.add_argument("--project", default=environ.get("CI_PROJECT_KEY", ""))
    run.add_argument("--repository", default=environ.get("CI_REPOSITORY", ""))
    run.add_argument("--request-id", default=environ.get("CI_REQUEST_ID", ""))
    run.add_argument("--branch", default="")
    run.add_argument("--commit", default="")
    run.add_argument("--graph", default="", help="optional Graphify export (revision, commit, modules, inferredEdges)")
    up = sub.add_parser("upload")
    up.add_argument("--report", required=True)
    args = parser.parse_args(argv)

    if args.command == "upload":
        try:
            code = upload_report(Path(args.report), environ)
        except (UploadError, OSError, KeyError, ValueError) as exc:
            print(f"quality upload failed: {exc}", file=sys.stderr)
            return 1
        print(f"quality upload: {code}")
        return 0

    source, out = Path(args.source).resolve(), Path(args.out).resolve()
    commit = args.commit or git_value(source, "rev-parse", "HEAD")
    branch = args.branch or git_value(source, "rev-parse", "--abbrev-ref", "HEAD")
    project = args.project or source.name
    outcomes = analyzer(args.family, source, out)
    try:
        architecture = quality_architecture.architecture_section(args.family, source, commit, args.graph or None)
        if architecture["modules"]:
            outcome = result("architecture", str(architecture["schemaVersion"]), "partial" if architecture["truncated"] else "complete", [])
            outcome["tool"]["findingCount"] = len(architecture["findings"])  # findings stay in the architecture section
            outcomes.append(outcome)
    except (OSError, ValueError) as error:
        architecture = None
        outcomes.append(result("architecture", "1", "error", [], str(error)))
    report = build_report(
        family=args.family, project=project, repository=args.repository or project, branch=branch, commit=commit,
        request_id=args.request_id, scope={"paths": ["."], "excludes": list(EXCLUDES)},
        config_hash=config_hash(source, args.family), outcomes=outcomes)
    if architecture is not None:
        report["architecture"] = architecture
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    counts = report["counts"]
    print(f"quality {args.family}: {counts['total']} findings {counts['byTool']} complete={report['complete']}")
    failed = [t for t in report["tools"] if t["status"] == "error"]
    for tool in failed:
        print(f"quality tool {tool['name']} failed: {tool.get('note', '')}", file=sys.stderr)
    status = 1 if failed else 0
    return status


if __name__ == "__main__":
    raise SystemExit(main())
