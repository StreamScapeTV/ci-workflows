#!/usr/bin/env python3
"""The report formats of ``report_lines.py`` (Agent State NS-37.7): each reader takes one report and returns
(findings, test numbers or None). Fields come only from what the report holds in its own places; nothing is searched
for in the text of a message.
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_runs  # noqa: E402
import quality_sarif  # noqa: E402


def finding(level: str, message: str, test: str | None = None, rule: str | None = None, path: str | None = None,
            line=None) -> dict:
    return {"level": level, "msg": message, "test": test, "rule": rule, "file": path, "line": line}


def inside(path: str | None, root: Path, base: Path | None = None) -> str | None:
    """A path or file URI relative to the checkout, else None."""
    if not path:
        return None
    if path.startswith("file:"):
        path = unquote(urlsplit(path).path)
    full = path if os.path.isabs(path) else os.path.join(base or os.getcwd(), path)
    return quality_runs.path_of({"uri": Path(os.path.realpath(full)).as_posix()}, None, root)


# ===== the readers: each returns (findings, test numbers or None)


def numbers() -> dict:
    return {"tests": 0, "passed": 0, "failed": 0, "skipped": 0}


def count(tests: dict, outcome: str) -> None:
    tests["tests"] += 1
    tests[outcome] += 1


def json_lines(path: Path) -> list:
    """The JSON objects of a report with one per line. Only "\\n" ends a line: Dart writes U+2028 in a string as it is."""
    return [json.loads(raw) for raw in path.read_text(encoding="utf-8").split("\n") if raw.startswith("{")]


def read_junit(path: Path, args) -> tuple:
    found, tests = [], numbers()
    generic = ("failure", "collection failure")

    def walk(node, suites: list) -> None:
        if node.tag == "testsuite" and node.get("name"):
            suites = suites + [node.get("name")]
        if node.tag != "testcase":
            for child in node:
                walk(child, suites)
            return
        bad = next((c for c in node if c.tag in ("failure", "error")), None)
        count(tests, "failed" if bad is not None else "skipped" if node.find("skipped") is not None else "passed")
        if bad is None:
            return
        owner = node.get("classname")
        if args.tool == "node":  # its classname is always "test"; the describe blocks are the suites
            owner = " > ".join(suites)
        case, where = node.get("name") or "", node.get("file")
        if args.tool == "node" and os.path.isabs(case):
            where, case = case, ""  # a test file that failed as a whole (Node 20 names it by its full path)
        name = ".".join(x for x in (owner, case) if x) or None
        message, text = bad.get("message") or "", (bad.text or "").strip()
        if args.tool == "node":
            message = html.unescape(message)  # Node's reporter escapes its attributes twice
        if (not message or message in generic) and text:  # the error itself is the traceback's last line
            message = ": ".join(x for x in (message, text.splitlines()[-1].strip()) if x)
        number = node.get("line")
        if number and number.isdigit():
            number = int(number) + (1 if args.tool == "pytest" else 0)  # pytest counts its lines from 0
        found.append(finding("error", message or bad.get("type") or "failed", test=name,
                             path=inside(where, args.root), line=number))

    walk(ET.parse(path).getroot(), [])
    return found, tests


def read_trx(path: Path, args) -> tuple:
    root = ET.parse(path).getroot()
    space = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
    classes = {t.get("id"): (t.find(f"{space}TestMethod") or ET.Element("x")).get("className", "")
               for t in root.iter(f"{space}UnitTest")}
    found, tests = [], numbers()
    for result in root.iter(f"{space}UnitTestResult"):
        outcome = result.get("outcome", "")
        kind = "passed" if outcome == "Passed" else "skipped" if outcome == "NotExecuted" else "failed"
        count(tests, kind)
        if kind != "failed":
            continue
        name, owner = result.get("testName", ""), classes.get(result.get("testId"), "").split(",")[0]
        if owner and not name.startswith(owner):
            name = f"{owner}.{name}"
        message = result.findtext(f"{space}Output/{space}ErrorInfo/{space}Message")
        found.append(finding("error", message or outcome, test=name))
    return found, tests


def read_sarif(path: Path, args, document: dict | None = None) -> tuple:
    sarif = document or json.loads(path.read_text(encoding="utf-8-sig"))
    found = []
    for run in sarif["runs"]:
        for result in run.get("results") or []:
            if result.get("kind") not in (None, "fail") or result.get("suppressions"):
                continue
            rule = quality_runs._rule(run, result) or {}
            level = result.get("level") or (rule.get("defaultConfiguration") or {}).get("level") or "warning"
            if level not in ("error", "warning") and not args.strict:
                continue  # a note is a suggestion the tool does not show as a warning
            message = (result.get("message") or {}).get("text") or (rule.get("shortDescription") or {}).get("text")
            at = ((result.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
            where = quality_runs.path_of(at.get("artifactLocation"), run.get("originalUriBaseIds"), args.root)
            found.append(finding("error" if level == "error" or args.strict else "warn",
                                 message or result.get("ruleId") or "finding", rule=result.get("ruleId"),
                                 path=where, line=(at.get("region") or {}).get("startLine")))
    return found, None


def read_eslint(path: Path, args) -> tuple:
    results, _ = quality_sarif.conv_eslint_json(path.read_text(encoding="utf-8"), fatal_findings=True)
    for result in results:
        for location in result.get("locations") or []:
            artifact = location["physicalLocation"]["artifactLocation"]
            artifact["uri"] = Path(artifact["uri"]).as_posix()
    return read_sarif(path, args, {"runs": [{"results": results}]})


def read_jest(path: Path, args) -> tuple:
    report = json.loads(path.read_text(encoding="utf-8"))
    found, tests = [], numbers()
    for suite in report["testResults"]:
        where = inside(suite.get("name"), args.root)
        cases = suite.get("assertionResults") or []
        for case in cases:
            state = case.get("status")
            count(tests, "passed" if state == "passed" else "failed" if state == "failed" else "skipped")
            if state == "failed":
                found.append(finding("error", "\n".join(case.get("failureMessages") or []) or "failed",
                                     test=" ".join([*(case.get("ancestorTitles") or []), case.get("title", "")]),
                                     path=where, line=(case.get("location") or {}).get("line")))
        if suite.get("status") == "failed" and not any(c.get("status") == "failed" for c in cases):
            found.append(finding("error", suite.get("message") or "the test file failed", path=where))
    return found, tests


def read_flutter_test(path: Path, args) -> tuple:
    suites, started, errors = {}, {}, {}
    found, tests = [], numbers()
    for event in json_lines(path):
        kind = event.get("type")
        if kind == "suite":
            suites[event["suite"]["id"]] = event["suite"].get("path")
        elif kind == "testStart":
            started[event["test"]["id"]] = event["test"]
        elif kind == "error":
            errors.setdefault(event["testID"], []).append(str(event.get("error", "")))
        elif kind == "testDone":
            test, result = started.get(event["testID"]) or {}, event.get("result")
            failed = result != "success"
            loading = event.get("hidden") or (not test.get("url") and str(test.get("name", "")).startswith("loading "))
            if loading and not failed:
                continue
            if not loading:
                count(tests, "failed" if failed else "skipped" if event.get("skipped") else "passed")
            if not failed:
                continue
            # A widget test starts in flutter_test: root_url and root_line are its place in the project's file.
            url, line = test.get("root_url") or test.get("url"), test.get("root_line") or test.get("line")
            where = inside(url, args.root) if str(url).startswith("file:") else None
            if not where:
                where, line = inside(suites.get(test.get("suiteID")), args.root), None
            name = None if loading else test.get("name")
            found.append(finding("error", "\n".join(errors.get(event["testID"], [])) or result, test=name,
                                 path=where, line=line))
    return found, tests


def read_dart_analyze(path: Path, args) -> tuple:
    text = path.read_text(encoding="utf-8")
    report = json.loads(text[text.index("{"):])
    found = []
    for item in report["diagnostics"]:
        where = item.get("location") or {}
        level = "warn" if item.get("severity") == "INFO" and not args.strict else "error"
        found.append(finding(level, item.get("problemMessage", ""), rule=item.get("code"),
                             path=inside(where.get("file"), args.root),
                             line=((where.get("range") or {}).get("start") or {}).get("line")))
    return found, None


def read_dart_format(path: Path, args) -> tuple:
    """``dart format --output=json``: one object per file with its formatted text; a file that differs is a finding."""
    found = []
    for item in json_lines(path):
        if Path(item["path"]).read_bytes().decode("utf-8-sig").replace("\r\n", "\n") != item["source"].replace("\r\n", "\n"):
            found.append(finding("error", "not formatted: dart format would change this file", rule="dart-format",
                                 path=inside(item["path"], args.root)))
    return found, None


def read_dotnet_format(path: Path, args) -> tuple:
    return [finding("error", change.get("FormatDescription", "not formatted"), rule=change.get("DiagnosticId"),
                    path=inside(document.get("FilePath"), args.root), line=change.get("LineNumber"))
            for document in json.loads(path.read_text(encoding="utf-8-sig"))
            for change in document.get("FileChanges") or []], None


def read_android_lint(path: Path, args) -> tuple:
    found = []
    for issue in ET.parse(path).getroot().iter("issue"):
        severity = issue.get("severity", "Warning")
        if severity == "Ignore":
            continue
        where = issue.find("location")
        where = where if where is not None else ET.Element("location")
        found.append(finding("error" if severity in ("Error", "Fatal") else "warn", issue.get("message", ""),
                             rule=issue.get("id"), path=inside(where.get("file"), args.root),
                             line=int(where.get("line", "0")) or None))
    return found, None


SWIFT_FORMAT = re.compile(r"(?:(?P<file>.+?):(?P<line>\d+):\d+: )?(?P<level>error|warning): "
                          r"(?:\[(?P<rule>[^\]]+)\] )?(?P<msg>.*)")


def read_swift_format(path: Path, args) -> tuple:
    """What `swift format lint` printed: FILE:LINE:COLUMN: error|warning: [Rule] message, or a line without a place."""
    found = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = SWIFT_FORMAT.fullmatch(raw.strip())
        if not match:
            continue
        item = finding("error" if match["level"] == "error" or args.strict else "warn", match["msg"],
                       rule=match["rule"], path=inside(match["file"], args.root),
                       line=int(match["line"]) if match["line"] else None)
        if item not in found:  # it prints some findings twice
            found.append(item)
    return found, None


def xcresult(*query: str) -> dict:
    out = subprocess.run(["xcrun", "xcresulttool", "get", *query], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def xcresult_parts(path: Path) -> list:
    if path.is_dir():
        return [xcresult("build-results", "--path", str(path)), xcresult("test-results", "tests", "--path", str(path))]
    return [json.loads(path.read_text(encoding="utf-8"))]  # the JSON xcresulttool printed


def executed(path: Path) -> dict:
    """{test bundle: the tests it executed, skipped ones not counted} of a result."""
    ran: dict = {}
    pending = [(node, "") for part in xcresult_parts(path) for node in part.get("testNodes") or []]
    while pending:
        node, bundle = pending.pop()
        kind = node.get("nodeType", "")
        if kind.endswith("test bundle"):
            bundle = node.get("name", "")
        if kind == "Test Case" and node.get("result") != "Skipped":
            ran[bundle] = ran.get(bundle, 0) + 1
        pending += [(child, bundle) for child in node.get("children") or []]
    return ran


def read_xcresult(path: Path, args) -> tuple:
    parts = xcresult_parts(path)
    found, tests = [], None
    for part in parts:
        for key, level in (("errors", "error"), ("warnings", "warn"), ("analyzerWarnings", "warn")):
            for issue in part.get(key) or []:
                url = str(issue.get("sourceURL") or "")
                place, _, fragment = url.partition("#")
                start = re.search(r"(?:^|&)StartingLineNumber=(\d+)", fragment)  # a URL's field, counted from 0
                found.append(finding(level, issue.get("message", ""), rule=issue.get("issueType"),
                                     path=inside(place, args.root), line=int(start[1]) + 1 if start else None))
        if part.get("testNodes"):
            tests = tests or numbers()
            for node in part["testNodes"]:
                walk_xcresult(node, [], found, tests, args.root)
    return found, tests


def walk_xcresult(node: dict, suites: list, found: list, tests: dict, root: Path) -> None:
    kind, children = node.get("nodeType"), node.get("children") or []
    if kind == "Test Case":
        result = node.get("result")
        state = "failed" if result == "Failed" else "skipped" if result == "Skipped" else "passed"
        count(tests, state)
        if state == "failed":
            messages, place, pending = [], {}, list(children)
            while pending:
                child = pending.pop(0)
                if child.get("nodeType") == "Failure Message":
                    messages.append(child.get("name", ""))
                    place = place or child.get("sourceLocation") or {}  # not every Xcode writes it
                pending += child.get("children") or []
            where = inside(place.get("filePath"), root)
            found.append(finding("error", "\n".join(messages) or "failed", test=".".join([*suites, node.get("name", "")]),
                                 path=where, line=place.get("lineNumber") if where else None))
        return
    if kind == "Test Suite":
        suites = suites + [node.get("name", "")]
    for child in children:
        walk_xcresult(child, suites, found, tests, root)


READERS = {"junit": read_junit, "trx": read_trx, "xcresult": read_xcresult, "sarif": read_sarif,
           "eslint": read_eslint, "jest": read_jest, "flutter-test": read_flutter_test,
           "dart-analyze": read_dart_analyze, "dart-format": read_dart_format,
           "dotnet-format": read_dotnet_format, "android-lint": read_android_lint, "swift-format": read_swift_format}
