#!/usr/bin/env python3
"""Finish the quality stage: one SARIF 2.1.0 file per analyzer plus ``summary.json`` (docs/convention-ci.md).

``scripts/ci/quality-common.sh`` runs the analyzers and records each run in ``<out>/raw/runs.tsv``
(analyzer, status ``ran|skipped|crashed``, version, exit code, format, note). ``finish`` then:

* converts the output of tools without SARIF (lizard, ``dart analyze``, custom_lint, PMD CPD XML, Code Climate
  JSON of knip and Periphery, ESLint JSON, dependency-cruiser JSON, import-linter, vulture) to SARIF;
* normalizes every SARIF file: paths relative to the project, a finding in a project file outside ``--tracked`` (the
  ``git ls-files`` list) dropped, so a tool that walks a folder never reports agent worktrees or git-ignored files, and a stable ``qualityFingerprint/v1`` in
  ``partialFingerprints`` (analyzer, rule, path and message with numbers removed, so a line move or a changed
  metric keeps the same finding);
* writes ``summary.json`` and ``report.json``, the runs Agent State records (``quality_runs.py``), and exits 1 only when a tool crashed or its output could not be read.
Findings never fail the stage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_runs  # noqa: E402

SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
FINGERPRINT = "qualityFingerprint/v1"


def finding(rule: str, level: str, message: str, path: str | None = None, line: int | None = None,
            column: int | None = None, more: list[tuple[str, int | None]] = ()) -> dict:
    def location(p: str, l: int | None, c: int | None = None) -> dict:
        physical: dict = {"artifactLocation": {"uri": p}}
        if l:
            physical["region"] = {"startLine": int(l), **({"startColumn": int(c)} if c else {})}
        return {"physicalLocation": physical}
    item = {"ruleId": rule, "level": level, "message": {"text": message.strip()}}
    places = ([(path, line, column)] if path else []) + [(p, l, None) for p, l in more]
    if places:
        item["locations"] = [location(*p) for p in places]
    return item


def text_lines(pattern: str, raw: str):
    return [m for m in (re.match(pattern, line) for line in raw.splitlines()) if m]


def conv_lizard(raw: str):
    return [finding("function-size-complexity", "warning", m["msg"], m["path"], int(m["line"]))
            for m in text_lines(r"^(?P<path>.+?):(?P<line>\d+): warning: (?P<msg>.+)$", raw)], []


DART_LEVEL = {"ERROR": "error", "WARNING": "warning", "INFO": "note"}


def conv_dart_machine(raw: str):
    out = []
    for line in raw.splitlines():
        parts = line.split("|", 7)
        if len(parts) == 8 and parts[0] in DART_LEVEL:
            out.append(finding(parts[2].lower(), DART_LEVEL[parts[0]], parts[7].replace("\\|", "|"), parts[3],
                               int(parts[4]), int(parts[5])))
    return out, []


def conv_custom_lint(raw: str):
    pattern = r"^\s*(?P<path>\S+):(?P<line>\d+):(?P<col>\d+) • (?P<msg>.+) • (?P<rule>\S+) • (?P<sev>\w+)\s*$"
    return [finding(m["rule"], DART_LEVEL.get(m["sev"].upper(), "warning"), m["msg"], m["path"], int(m["line"]),
                    int(m["col"])) for m in text_lines(pattern, raw)], []


def conv_cpd_xml(raw: str):
    out, errors = [], []
    if not raw.strip():
        return out, errors
    for node in ET.fromstring(raw).iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "error":
            errors.append(f"{node.get('filename')}: {node.get('msg')}")
        if tag != "duplication":
            continue
        places = [(f.get("path"), int(f.get("line") or 0) or None) for f in node if f.tag.endswith("file")]
        paths = ", ".join(sorted({p for p, _ in places}))
        message = f"{node.get('lines')} duplicated lines ({node.get('tokens')} tokens) in {len(places)} places: {paths}"
        first, *rest = places
        out.append(finding("duplicated-code", "warning", message, first[0], first[1], more=rest))
    return out, errors


CODECLIMATE_LEVEL = {"blocker": "error", "critical": "error", "major": "warning", "minor": "warning", "info": "note"}


def conv_codeclimate(raw: str):
    out = []
    for item in json.loads(raw or "[]"):
        where = item.get("location") or {}
        line = (where.get("lines") or {}).get("begin") or ((where.get("positions") or {}).get("begin") or {}).get("line")
        out.append(finding(str(item.get("check_name", "issue")), CODECLIMATE_LEVEL.get(item.get("severity"), "warning"),
                           str(item.get("description", "")), where.get("path"), line))
    return out, []


def conv_eslint_json(raw: str, fatal_findings: bool = False):
    out, errors = [], []
    for entry in json.loads(raw or "[]"):
        for m in entry.get("messages", []):
            if m.get("fatal") and not fatal_findings:
                errors.append(f"{entry.get('filePath')}: {m.get('message')}")
                continue
            out.append(finding(str(m.get("ruleId") or "eslint"), "error" if m.get("severity") == 2 else "warning",
                               str(m.get("message", "")), entry.get("filePath"), m.get("line"), m.get("column")))
    return out, errors


DEPCRUISE_LEVEL = {"error": "error", "warn": "warning", "info": "note"}


def conv_depcruise_json(raw: str):
    violations = (json.loads(raw).get("summary") or {}).get("violations", []) if raw.strip() else []
    return [finding(str((v.get("rule") or {}).get("name", "dependency-rule")),
                    DEPCRUISE_LEVEL.get((v.get("rule") or {}).get("severity"), "warning"),
                    f"{v.get('from')} must not depend on {v.get('to')}", v.get("from")) for v in violations], []


def conv_import_linter(raw: str):
    return [finding("broken-contract", "error", m.group(0))
            for m in text_lines(r"^\s*(\S+) is not allowed to import (\S+)", raw)], []


def conv_vulture(raw: str):
    pattern = r"^(?P<path>.+?):(?P<line>\d+): (?P<msg>.+?) \(\d+% confidence(?:, \d+ lines?)?\)$"
    return [finding(re.sub(r"[^a-z]+", "-", m["msg"].split("'")[0].strip().lower()).strip("-") or "dead-code",
                    "warning", m["msg"], m["path"], int(m["line"])) for m in text_lines(pattern, raw)], []


CONVERTERS = {"lizard": conv_lizard, "dart-machine": conv_dart_machine, "custom-lint": conv_custom_lint,
              "cpd-xml": conv_cpd_xml, "codeclimate": conv_codeclimate, "eslint-json": conv_eslint_json,
              "depcruise-json": conv_depcruise_json, "import-linter": conv_import_linter, "vulture": conv_vulture}


def converted(name: str, version: str, results: list, errors: list) -> dict:
    rules = sorted({r["ruleId"] for r in results})
    invocation = {"executionSuccessful": not errors,
                  "toolExecutionNotifications": [{"level": "warning", "message": {"text": e}} for e in errors]}
    return {"version": "2.1.0", "$schema": SCHEMA, "runs": [{
        "tool": {"driver": {"name": name, "version": version, "rules": [{"id": r} for r in rules]}},
        "results": results, "invocations": [invocation]}]}


def relative(uri: str, root: Path) -> str:
    path = unquote(uri[len("file://"):]) if uri.startswith("file://") else uri
    if os.path.isabs(path):
        try:
            return Path(os.path.realpath(path)).relative_to(os.path.realpath(root)).as_posix()
        except ValueError:
            return path
    return path[2:] if path.startswith("./") else path


def tracked_name(path: str, root: Path, names: dict[str, list[str]]) -> str:
    """The name Git tracks the reported file under: on a case-insensitive disk (macOS) a tool that walks a folder
    reports ``App/x`` for a tracked ``app/x`` after a rename that changed only the case."""
    found = names.get(path.casefold(), [])
    if path not in found:
        for name in found:
            try:
                if os.path.samefile(root / path, root / name):
                    return name
            except OSError:
                pass
    return path


def untracked(paths: list[str], tracked: set[str] | None) -> bool:
    """The finding's first location is a file of the project that is not tracked."""
    return (tracked is not None and bool(paths) and not os.path.isabs(paths[0]) and not paths[0].startswith("../")
            and paths[0] not in tracked)


def normalize(analyzer: str, sarif: dict, root: Path, tracked: set[str] | None = None) -> dict:
    """Relative paths and a stable fingerprint for every result (a repeated equal finding gets an index); with
    ``tracked`` a result whose first location is a project file outside it is dropped."""
    sarif["version"], sarif["$schema"] = "2.1.0", SCHEMA
    names: dict[str, list[str]] = {}
    for name in tracked or ():
        names.setdefault(name.casefold(), []).append(name)
    for run in sarif.setdefault("runs", []):
        seen: dict[str, int] = {}
        kept = []
        for result in run.setdefault("results", []):
            paths = []
            for location in result.get("locations") or []:
                artifact = (location.get("physicalLocation") or {}).get("artifactLocation") or {}
                if "uri" in artifact:
                    artifact["uri"] = tracked_name(relative(str(artifact["uri"]), root), root, names)
                    paths.append(artifact["uri"])
            if untracked(paths, tracked):
                continue
            kept.append(result)
            message = re.sub(r"\d+", "0", str((result.get("message") or {}).get("text", "")))
            base = hashlib.sha256("\x1f".join([analyzer, str(result.get("ruleId", "")), *sorted(set(paths)),
                                               message]).encode()).hexdigest()[:32]
            seen[base] = seen.get(base, 0) + 1
            key = base if seen[base] == 1 else hashlib.sha256(f"{base}\x1f{seen[base]}".encode()).hexdigest()[:32]
            result.setdefault("partialFingerprints", {})[FINGERPRINT] = key
        run["results"] = kept
    return sarif


def read_runs(out: Path) -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = {}
    path = out / "raw/runs.tsv"
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else []:
        name, status, version, code, fmt, part, note = (line.split("\t") + [""] * 7)[:7]
        runs.setdefault(name, []).append({"status": status, "version": version, "code": code, "format": fmt,
                                          "part": part, "note": note})
    return runs


def build(name: str, parts: list[dict], out: Path) -> tuple[dict | None, bool, str]:
    """(SARIF, complete, note) of one analyzer; raises ValueError when its output cannot be read."""
    fmt, version = parts[0]["format"], parts[0]["version"]
    raws = [(out / "raw" / (f"{name}.{p['part']}.out" if p["part"] else f"{name}.out")) for p in parts]
    texts = [r.read_text(encoding="utf-8", errors="replace") if r.is_file() else "" for r in raws]
    try:
        if fmt == "sarif":
            written = out / f"{name}.sarif"
            text = written.read_text(encoding="utf-8") if written.is_file() else "".join(texts)
            sarif = json.loads(text) if text.strip() else converted(name, version, [], [])
            if not isinstance(sarif, dict) or not isinstance(sarif.get("runs", []), list):
                raise ValueError("not a SARIF log")
        elif fmt in CONVERTERS:
            results, errors = [], []
            for text in texts:
                found, failed = CONVERTERS[fmt](text)
                results += found
                errors += failed
            sarif = converted(name, version, results, errors)
        else:
            raise ValueError(f"unknown format {fmt}")
    except (ValueError, ET.ParseError, AttributeError, TypeError) as error:
        raise ValueError(f"{name}: unreadable output ({error})") from error
    invocations = [i for run in sarif.get("runs", []) for i in run.get("invocations") or []]
    return sarif, all(i.get("executionSuccessful", True) for i in invocations), ""


def not_analyzed(sarif: dict, root: Path) -> list[str]:
    """What an incomplete tool said it could not read, one line each, relative to the project and redacted."""
    texts = [str((n.get("message") or {}).get("text", "")) for run in sarif.get("runs", [])
             for i in run.get("invocations") or [] if not i.get("executionSuccessful", True)
             for n in i.get("toolExecutionNotifications") or []]
    for top in (os.path.realpath(root), str(root)):
        texts = [t.replace(top.rstrip("/") + "/", "") for t in texts]
    return [" ".join(quality_runs.redact_text(t).split()) for t in texts]


def finish(out: Path, root: Path, tracked: Path | None = None) -> int:
    analyzers, failed = [], []
    files = set(tracked.read_text(encoding="utf-8").splitlines()) if tracked else None
    for name, parts in read_runs(out).items():
        entry = {"name": name, "ran": any(p["status"] != "skipped" for p in parts),
                 "version": next((p["version"] for p in parts if p["version"]), "") or None, "complete": False,
                 "exitCodes": [int(p["code"]) for p in parts if p["code"].lstrip("-").isdigit()], "results": 0,
                 "sarif": None, "note": "; ".join(p["note"] for p in parts if p["note"])}
        if not entry["ran"]:
            analyzers.append(entry)
            continue
        if any(p["status"] == "crashed" for p in parts):
            failed.append(name)
            entry["note"] = entry["note"] or "the tool crashed"
            analyzers.append(entry)
            continue
        try:
            sarif, complete, note = build(name, parts, out)
        except ValueError as error:
            failed.append(name)
            entry["note"] = str(error)
            analyzers.append(entry)
            continue
        found = sum(len(r.get("results") or []) for r in sarif.get("runs", []))
        sarif = normalize(name, sarif, root, files)
        dropped = found - sum(len(r["results"]) for r in sarif["runs"])
        if dropped:
            print(f"quality: {name}: dropped {dropped} findings outside the tracked files")
        if not complete:
            missed = not_analyzed(sarif, root)
            for line in missed:
                print(f"quality: {name}: not analyzed: {line}")
            note = "; ".join(missed) if missed else "files it could not analyze"
            note = f"incomplete, not analyzed: {note}"
        (out / f"{name}.sarif").write_text(json.dumps(sarif, indent=1) + "\n", encoding="utf-8")
        entry.update(complete=complete and len({p["status"] for p in parts}) == 1, sarif=f"{name}.sarif",
                     results=sum(len(r.get("results", [])) for r in sarif["runs"]), note=entry["note"] or note)
        analyzers.append(entry)
    summary = {"schemaVersion": 1, "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "analyzers": analyzers, "ran": [a["name"] for a in analyzers if a["ran"]],
               "skipped": [a["name"] for a in analyzers if not a["ran"]], "failed": failed}
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    quality_runs.write_report(out, root, analyzers, ok=not failed)
    print(f"quality: ran {', '.join(summary['ran']) or 'none'}; skipped {', '.join(summary['skipped']) or 'none'}"
          f"; failed {', '.join(failed) or 'none'}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("finish", help="convert, normalize and summarize <out>")
    run.add_argument("--out", required=True, type=Path)
    run.add_argument("--root", default=".", type=Path)
    run.add_argument("--tracked", type=Path, help="the tracked files (git ls-files), one per line")
    args = parser.parse_args(argv)
    return finish(args.out, args.root, args.tracked)


if __name__ == "__main__":
    sys.exit(main())
