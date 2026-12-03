#!/usr/bin/env python3
"""Verified module graph and architecture findings for the quality report (ci-workflows #1233).

``architecture_section(family, source, commit, graph_path)`` returns the ``architecture`` section of report contract v1
(``architecture.schemaVersion`` 1). Adapters read build manifests and the repository's own architecture rules; this
module invents no layers and no rules.

* swift (iptv-apple): ``Packages/*/Package.swift`` targets and dependencies (declared edges), ``import`` statements of
  target sources (observed edges), rules from ``scripts/spm/allowed-dependencies.json`` and
  ``scripts/spm/test-support-import-baseline.txt`` (exceptions), ``APP_TARGET_IMPORTS`` of
  ``scripts/check-package-dependencies.py``.
* kotlin (iptv-android): ``settings.gradle.kts`` ``include(...)`` and ``project(":x")`` dependencies of every module
  build file (declared edges), test-support rule constants of ``scripts/guards/check_no_test_support_in_production.py``.
  No observed edges: Gradle does not tie a source package to a module, and inferring that would be a guess.

Edge kinds stay apart: ``declared`` (manifest), ``observed`` (an import in a source file) and ``inferred`` (a name
match without a manifest or import proof). Only a broken rule with evidence is a finding (forbidden edge, forbidden
cycle, test support in production); a ``candidate`` (hotspot) is never a finding. An exception (a baseline entry) keeps
the edge and marks it ``exception``. Graphify links are optional metadata: findings never read the graph.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ARCH_SCHEMA_VERSION = 1
MAX_MODULES = 500
MAX_EDGES = 3000
MAX_FINDINGS = 500
MAX_CANDIDATES = 10
MAX_LINKS_PER_MODULE = 20
SKIP_DIRS = {".build", "build", "DerivedData", ".git", "node_modules", "Pods", "Carthage", ".gradle"}

TARGET_RE = re.compile(r"\.(target|testTarget|executableTarget)\s*\(")
NAME_RE = re.compile(r'name:\s*"([^"]+)"')
PATH_RE = re.compile(r'\bpath:\s*"([^"]+)"')
DEP_ENTRY_RE = re.compile(r'\.product\s*\(\s*name:\s*"([^"]+)"[^)]*\)|\.target\s*\(\s*name:\s*"([^"]+)"|"([^"]+)"')
IMPORT_RE = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*import\s+(?:(?:struct|class|enum|protocol|typealias|func|var|let)\s+)?([A-Za-z_]\w*)", re.M)
INCLUDE_RE = re.compile(r'^\s*include\(\s*"(:[^"]+)"', re.M)
GRADLE_DEP_RE = re.compile(r"^\s*(\w+)\s*\(\s*(?:platform\()?\s*project\(\s*\"?:?([^\")]+)\"?\s*\)")


def module_id(family: str, name: str) -> str:
    return f"{family}:{name.strip(':')}"


# --- helpers ------------------------------------------------------------------------------------------------------

def _mask_comments(text: str) -> str:
    """Comments replaced by spaces; newlines kept so offsets still give the right line."""
    def blank(match: re.Match) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))
    text = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
    return re.sub(r"(?m)(?:^|(?<=[\s,\[(]))//[^\n\"]*$", blank, text)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _matching_paren(text: str, open_index: int) -> int:
    depth, in_string, index = 0, False, open_index
    while index < len(text):
        char = text[index]
        if in_string:
            if char == "\\":
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    raise ValueError("unbalanced parentheses")


def _constant(path: Path, name: str):
    """A module-level literal (``NAME = (...)`` or ``frozenset({...})``) of a repository guard, or None."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            value = node.value
            if isinstance(value, ast.Call) and value.args:
                value = value.args[0]
            try:
                return ast.literal_eval(value)
            except ValueError:
                return None
    return None


def _walk(root: Path, suffix: str):
    if not root.is_dir():
        return
    for path in sorted(root.rglob(f"*{suffix}")):
        if not SKIP_DIRS.intersection(path.relative_to(root).parts):
            yield path


def _edge(source_id, target_id, kind, path, line, *, status="ok", rule=None, config=None, occurrences=1):
    edge = {"from": source_id, "to": target_id, "kind": kind, "status": status,
            "evidence": {"path": path, "line": line}, "occurrences": occurrences}
    if rule:
        edge["rule"] = rule
    if config:
        edge["configuration"] = config
    return edge


def _finding(rule, ref, kind, message, source_id, target_id, path, line):
    return {"rule": rule, "ruleRef": ref, "kind": kind, "message": message, "from": source_id, "to": target_id,
            "evidence": {"path": path, "line": line}, "severity": "error",
            "fingerprint": "|".join((rule, kind, source_id, target_id or ""))}


def find_cycles(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Strongly connected components with more than one node, or a self loop (Tarjan, iterative)."""
    graph: dict[str, list[str]] = {}
    for a, b in edges:
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, [])
    index, low, on, stack, out, counter = {}, {}, set(), [], [], [0]
    for start in sorted(graph):
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        index[start] = low[start] = counter[0]
        counter[0] += 1
        stack.append(start)
        on.add(start)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter[0]
                    counter[0] += 1
                    stack.append(child)
                    on.add(child)
                    work.append((child, iter(sorted(graph[child]))))
                    advanced = True
                    break
                if child in on:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in graph[node]:
                    out.append(sorted(component))
    return sorted(out)


def _is_test_config(config: str | None) -> bool:
    # a test configuration (testImplementation, androidTestImplementation) may point back at the module under test
    return bool(config) and config.lower().startswith(("test", "androidtest", "debugandroidtest"))


def _cycle_findings(edges: list[dict], ref: str) -> list[dict]:
    declared = [e for e in edges if e["kind"] == "declared" and not _is_test_config(e.get("configuration"))]
    findings = []
    for component in find_cycles([(e["from"], e["to"]) for e in declared]):
        members = set(component)
        evidence = next(e for e in declared if e["from"] in members and e["to"] in members)
        findings.append(_finding("no-cycle", ref, "forbidden-cycle", "dependency cycle: " + " -> ".join(component + component[:1]),
                                 component[0], component[-1], evidence["evidence"]["path"], evidence["evidence"]["line"]))
        for edge in declared:
            if edge["from"] in members and edge["to"] in members:
                edge["status"] = "violation"
                edge.setdefault("rule", "no-cycle")
    return findings


# --- swift ----------------------------------------------------------------------------------------------------------

def parse_package(text: str):
    """[(kind, name, path or None, [(dependency, line)])] of one Package.swift."""
    masked = _mask_comments(text)
    targets = []
    for match in TARGET_RE.finditer(masked):
        open_index = match.end() - 1
        block = masked[open_index:_matching_paren(masked, open_index) + 1]
        name = NAME_RE.search(block)
        if not name:
            continue
        path = PATH_RE.search(block)
        deps = []
        marker = re.search(r"dependencies\s*:\s*\[", block)
        if marker:
            start = marker.end() - 1
            depth = 0
            for i in range(start, len(block)):
                depth += block[i] == "["
                depth -= block[i] == "]"
                if depth == 0:
                    inner_offset = open_index + start + 1
                    inner = block[start + 1:i]
                    for entry in DEP_ENTRY_RE.finditer(inner):
                        deps.append((next(g for g in entry.groups() if g), _line_of(masked, inner_offset + entry.start())))
                    break
        targets.append((match.group(1), name.group(1), path.group(1) if path else None, deps))
    return targets


def _swift_rules(source: Path):
    table_path = source / "scripts/spm/allowed-dependencies.json"
    try:
        table = json.loads(table_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    baseline_path = source / "scripts/spm/test-support-import-baseline.txt"
    try:
        baseline = {l.strip() for l in baseline_path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")}
    except OSError:
        baseline = set()
    app_imports = _constant(source / "scripts/check-package-dependencies.py", "APP_TARGET_IMPORTS")
    return table, baseline, set(app_imports) if app_imports else None


def swift_adapter(source: Path):
    modules, edges, findings, rules = {}, [], [], []
    loaded = _swift_rules(source)
    table = loaded[0] if loaded else {}
    allowed = table.get("allowed", {})
    support = set(table.get("test_support_targets", []))
    ui_packages = set(table.get("ui_packages", []))
    baseline = loaded[1] if loaded else set()
    app_imports = loaded[2] if loaded else None
    table_ref = "scripts/spm/allowed-dependencies.json"
    if loaded:
        rules.append({"id": "allowed-dependencies", "ref": table_ref, "kind": "allowlist"})
        rules.append({"id": "no-test-support-in-production", "ref": "scripts/spm/test-support-import-baseline.txt", "kind": "forbidden-edge"})
    if app_imports:
        rules.append({"id": "app-target-imports", "ref": "scripts/check-package-dependencies.py#APP_TARGET_IMPORTS", "kind": "allowlist"})
    rules.append({"id": "no-cycle", "ref": "report contract v1 architecture.rules", "kind": "forbidden-cycle"})

    target_dirs: dict[str, Path] = {}
    for manifest in _walk(source / "Packages", "Package.swift"):
        rel = manifest.relative_to(source).as_posix()
        package = manifest.parent.name
        for kind, name, path, deps in parse_package(manifest.read_text(encoding="utf-8")):
            is_test = kind == "testTarget"
            role = "test" if is_test else "test-support" if name in support else "ui" if package in ui_packages else None
            modules[name] = {"id": module_id("swift", name), "name": name, "package": package, "kind": "test" if is_test else "app" if kind == "executableTarget" else "library",
                             "root": (manifest.parent / (path or ("Tests" if is_test else "Sources") + "/" + name)).relative_to(source).as_posix(),
                             "role": role, "manifest": rel, "_deps": deps}
            target_dirs[name] = manifest.parent / (path or ("Tests" if is_test else "Sources") + "/" + name)
    app_dir = source / "streamscapetv"
    if app_dir.is_dir():
        modules["streamscapetv"] = {"id": module_id("swift", "streamscapetv"), "name": "streamscapetv", "kind": "app", "root": "streamscapetv",
                                    "role": "app", "manifest": "streamscapetv.xcodeproj", "_deps": []}
        target_dirs["streamscapetv"] = app_dir
    known = set(modules)

    def permitted(name: str) -> bool | None:
        info = modules[name]
        if not loaded or info["kind"] == "app":
            return None
        if info["kind"] == "test":
            subject = name.removesuffix("Tests")
            base = set(allowed.get(subject, [])) | {subject} | support
            return base
        return set(allowed[name]) if name in allowed else False

    for name, info in sorted(modules.items()):
        allow = permitted(name)
        for dep, line in info["_deps"]:
            if dep not in known:
                continue  # an external product: external_packages is not a module edge
            status, rule = "ok", None
            if allow is False:
                status, rule = "violation", "allowed-dependencies"
                findings.append(_finding(rule, table_ref, "forbidden-edge", f"target {name} is not in the allowed-dependencies table", info["id"], modules[dep]["id"], info["manifest"], line))
            elif allow is not None and dep not in allow:
                status, rule = "violation", "allowed-dependencies"
                findings.append(_finding(rule, table_ref, "forbidden-edge", f"{name} may not depend on {dep}", info["id"], modules[dep]["id"], info["manifest"], line))
            elif loaded and info["kind"] == "library" and info["role"] != "test-support" and dep in support:
                status, rule = "violation", "no-test-support-in-production"
                findings.append(_finding(rule, "scripts/spm/allowed-dependencies.json#test_support_targets", "forbidden-edge", f"production target {name} links test-support target {dep}", info["id"], modules[dep]["id"], info["manifest"], line))
            edges.append(_edge(info["id"], modules[dep]["id"], "declared", info["manifest"], line, status=status, rule=rule))

    # observed: imports of known modules in target sources, grouped per (from, to)
    declared_by_pair = {(e["from"], e["to"]): e for e in edges}
    observed: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for name, directory in target_dirs.items():
        for file in _walk(directory, ".swift"):
            rel = file.relative_to(source).as_posix()
            text = _mask_comments(file.read_text(encoding="utf-8", errors="replace"))
            for match in IMPORT_RE.finditer(text):
                target = match.group(1)
                if target in known and target != name:
                    observed.setdefault((name, target), []).append((rel, _line_of(text, match.start())))
    for (name, target), uses in sorted(observed.items()):
        info, to = modules[name], modules[target]
        allow = permitted(name) if info["kind"] == "library" else None
        status, rule, evidence_use = "ok", None, uses[0]
        if loaded and info["kind"] in ("library", "app") and info["role"] != "test-support" and target in support:
            fresh = [u for u in uses if u[0] not in baseline]
            status, rule = ("violation", "no-test-support-in-production") if fresh else ("exception", "no-test-support-in-production")
            evidence_use = (fresh or uses)[0]
        elif allow is not None and allow is not False and target not in allow and not (name == "streamscapetv"):
            status, rule = "violation", "allowed-dependencies"
        elif name == "streamscapetv" and app_imports is not None and target not in app_imports and target.startswith("SS"):
            status, rule = "violation", "app-target-imports"
        declared_edge = declared_by_pair.get((info["id"], to["id"]))
        if status == "violation" and declared_edge is not None and declared_edge.get("status") == "violation" and declared_edge.get("rule") == rule:
            # the declared edge already carries this violation: attach the import as evidence, no second finding or edge
            declared_edge["verified"] = True
            declared_edge["observedEvidence"] = {"path": evidence_use[0], "line": evidence_use[1], "occurrences": len(uses)}
            continue
        if status == "violation":
            ref = next(r["ref"] for r in rules if r["id"] == rule)
            findings.append(_finding(rule, ref, "forbidden-edge", f"{name} imports {target}", info["id"], to["id"], evidence_use[0], evidence_use[1]))
        if declared_edge is not None and status == "ok":
            declared_edge["verified"] = True  # the declared dependency is used: an import proves it
            declared_edge["observedEvidence"] = {"path": uses[0][0], "line": uses[0][1], "occurrences": len(uses)}
            continue
        edges.append(_edge(info["id"], to["id"], "observed", evidence_use[0], evidence_use[1], status=status, rule=rule, occurrences=len(uses)))
    return modules, edges, findings, rules


# --- kotlin -----------------------------------------------------------------------------------------------------------

def kotlin_adapter(source: Path):
    modules, edges, findings = {}, [], []
    try:
        settings = (source / "settings.gradle.kts").read_text(encoding="utf-8")
    except OSError:
        return modules, edges, findings, []
    guard = source / "scripts/guards/check_no_test_support_in_production.py"
    support_names = _constant(guard, "TEST_SUPPORT")
    linkable = _constant(guard, "LINKABLE_MODULES") or ()
    configs = _constant(guard, "PRODUCTION_CONFIGS")
    rules = [{"id": "no-cycle", "ref": "report contract v1 architecture.rules", "kind": "forbidden-cycle"}]
    guard_ref = "scripts/guards/check_no_test_support_in_production.py"
    if support_names and configs:
        rules.insert(0, {"id": "no-test-support-in-production", "ref": guard_ref, "kind": "forbidden-edge"})

    def is_support(path: str) -> bool:
        return bool(support_names) and path.strip(":").replace(":", "/").rsplit("/", 1)[-1] in support_names

    paths = [m.group(1) for m in INCLUDE_RE.finditer(settings)]
    for gradle_path in paths:
        directory = gradle_path.strip(":").replace(":", "/")
        build = source / directory / "build.gradle.kts"
        modules[gradle_path] = {"id": module_id("gradle", gradle_path), "name": gradle_path, "kind": "library",
                                "root": directory, "role": "test-support" if is_support(gradle_path) else None,
                                "manifest": (build.relative_to(source).as_posix() if build.is_file() else "settings.gradle.kts")}
    for gradle_path, info in sorted(modules.items()):
        build = source / info["manifest"]
        if info["manifest"] == "settings.gradle.kts":
            continue
        for number, line in enumerate(build.read_text(encoding="utf-8", errors="replace").split("\n"), 1):
            match = GRADLE_DEP_RE.match(line)
            if not match:
                continue
            config, dep = match.group(1), ":" + match.group(2).lstrip(":")
            if dep not in modules:
                continue
            status, rule = "ok", None
            if support_names and configs and config in configs and is_support(dep) and not is_support(gradle_path) and info["root"] not in linkable:
                status, rule = "violation", "no-test-support-in-production"
                findings.append(_finding(rule, guard_ref, "forbidden-edge", f"production configuration `{config}` of {gradle_path} links test-support module {dep}", info["id"], modules[dep]["id"], info["manifest"], number))
            edges.append(_edge(info["id"], modules[dep]["id"], "declared", info["manifest"], number, status=status, rule=rule, config=config))
    return modules, edges, findings, rules


# --- graph + section ----------------------------------------------------------------------------------------------------

def load_graph(path: str | None, commit: str) -> tuple[dict, dict]:
    """(graph status block, module id -> links). A missing, unreadable or stale graph is labelled; never an error."""
    if not path:
        return {"status": "missing", "note": "no graph supplied"}, {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        revision, graph_commit = str(data["revision"]), str(data.get("commit", ""))
        nodes = data.get("modules", {})
        if not isinstance(nodes, dict):
            raise ValueError("modules")
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "missing", "note": "graph unreadable"}, {}
    stale = bool(graph_commit) and graph_commit != commit
    block = {"status": "stale" if stale else "current", "revision": revision, "commit": graph_commit}
    block["inferredEdges"] = [e for e in data.get("inferredEdges", []) if isinstance(e, dict) and e.get("from") and e.get("to")][:MAX_EDGES]
    links = {}
    for key, value in nodes.items():
        if isinstance(value, dict):
            links[key] = {name: [str(v) for v in value.get(name, [])][:MAX_LINKS_PER_MODULE] for name in ("paths", "symbols", "specs", "tests") if value.get(name)}
    return block, links


def architecture_section(family: str, source: Path, commit: str, graph_path: str | None = None) -> dict:
    modules, edges, findings, rules = (swift_adapter if family == "swift" else kotlin_adapter)(source)
    findings += _cycle_findings(edges, "report contract v1 architecture.rules")
    graph, links = load_graph(graph_path, commit)
    ids = {m["id"] for m in modules.values()}
    for item in graph.pop("inferredEdges", []):
        # a graph-inferred edge is a candidate: never a finding, even where the pair would break a rule if declared
        if item["from"] in ids and item["to"] in ids:
            edges.append(_edge(item["from"], item["to"], "inferred", str(item.get("path", "")), int(item.get("line", 0) or 0), status="candidate"))
    fan_in: dict[str, int] = {}
    fan_out: dict[str, int] = {}
    for e in edges:
        if e["kind"] == "declared":
            fan_out[e["from"]] = fan_out.get(e["from"], 0) + 1
            fan_in[e["to"]] = fan_in.get(e["to"], 0) + 1
    hot = sorted(fan_in, key=lambda m: (-fan_in[m], m))[:MAX_CANDIDATES]
    candidates = [{"kind": "hotspot", "module": m, "fanIn": fan_in[m], "fanOut": fan_out.get(m, 0), "status": "candidate"} for m in hot if fan_in[m] > 1]
    out_modules = []
    for name in sorted(modules, key=lambda n: modules[n]["id"]):
        item = {k: v for k, v in modules[name].items() if not k.startswith("_") and v is not None}
        if item["id"] in links:
            item["graphify"] = links[item["id"]]
        out_modules.append(item)
    truncated = len(out_modules) > MAX_MODULES or len(edges) > MAX_EDGES or len(findings) > MAX_FINDINGS
    edges.sort(key=lambda e: (e["from"], e["to"], e["kind"]))
    return {
        "schemaVersion": ARCH_SCHEMA_VERSION, "family": family, "commit": commit, "graph": graph,
        "rules": rules, "modules": out_modules[:MAX_MODULES], "edges": edges[:MAX_EDGES],
        "findings": findings[:MAX_FINDINGS], "candidates": candidates, "truncated": truncated,
        "counts": {"modules": len(out_modules), "edges": len(edges), "findings": len(findings),
                   "byKind": {kind: sum(1 for e in edges if e["kind"] == kind) for kind in ("declared", "observed", "inferred")},
                   "exceptions": sum(1 for e in edges if e["status"] == "exception")},
    }
