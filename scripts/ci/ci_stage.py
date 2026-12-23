#!/usr/bin/env python3
"""Resolve the command of one ecosystem stage without a per-project script.

Convention first: a project that follows its ecosystem's standard needs no ``.ci`` directory.
Transition: while a project still ships a tracked, executable ``.ci/<stage>.sh``, that script is used
instead. Only node and python resolve here (ci_run_job.py); gradle and xcode go through central-ci-dispatch.yml.
A stage the project does not support fails with a message that says what to provide.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys



def lint_enabled() -> bool:
    """Lint is switched off for every repository (owner, 10 Dec 2026). Set CIW_LINT_ENABLED=1 to switch it back on."""
    return os.environ.get("CIW_LINT_ENABLED") == "1"


def split_lint(stages: list) -> tuple[list, list]:
    """-> (stages to run, stages switched off)."""
    off = [s for s in stages if s == "lint" and not lint_enabled()]
    return [s for s in stages if s not in off], off


def report_lint_off(off: list, ok: bool) -> None:
    """Write the switched-off stages as skipped (and the request result) to $GITHUB_OUTPUT."""
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write("".join(f"{stage}=skipped\n" for stage in off))
            if ok:
                handle.write("request_ok=true\n")


SCRIPT = {"lint": ".ci/lint.sh", "build": ".ci/build.sh", "test": ".ci/test.sh"}


def _tracked(source: Path, relative: str):
    result = subprocess.run(["git", "-C", str(source), "ls-files", "-s", "--", relative],
                            capture_output=True, text=True, check=True).stdout.split()
    return result[0] if result else None


def _tracked_names(source: Path) -> list:
    raw = subprocess.run(["git", "-C", str(source), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [item.decode() for item in raw.split(b"\0") if item]


def _fail(message: str):
    raise SystemExit(message)


def _skip(reason: str):
    return {"mode": "skip", "argv": [], "reason": reason}


def _script(source: Path, stage: str):
    relative = SCRIPT[stage]
    mode = _tracked(source, relative)
    if mode is None:
        return None
    path = source / relative
    if mode != "100755" or path.is_symlink() or not path.is_file():
        _fail(f"{relative} must be a tracked regular executable file (mode 100755)")
    return {"mode": "script", "argv": ["./" + relative]}


def python_parts(source: Path, stage: str):
    """Pieces of the Python convention: ('skip', reason) or ('ok', {venv, deps, tools, run})."""
    names = _tracked_names(source)
    top = {n for n in names if "/" not in n}
    text = ""
    for name in sorted(top):
        if name == "pyproject.toml" or (name.startswith("requirements") and name.endswith(".txt")):
            text += (source / name).read_text(encoding="utf-8", errors="replace")
    if "pyproject.toml" not in top and not any(n.startswith("requirements") for n in top):
        if stage != "test":  # a project with transition scripts only (no manifest) has no lint or build convention: skipped
            return "skip", f"no {stage} convention: provide pyproject.toml or requirements.txt"
        _fail("Python convention: provide pyproject.toml or requirements.txt")
    venv = "python3 -m venv .ci-venv && . .ci-venv/bin/activate && python -m pip install --quiet --upgrade pip"
    if "requirements-dev.txt" in top:
        deps = "python -m pip install --quiet -r requirements-dev.txt"
    elif "requirements.txt" in top:
        deps = "python -m pip install --quiet -r requirements.txt"
    else:
        deps = "(python -m pip install --quiet -e '.[dev]' || python -m pip install --quiet -e .)"
    if stage == "lint":
        if "[tool.ruff" not in text and "ruff.toml" not in top and ".ruff.toml" not in top:
            return "skip", "no lint convention: configure ruff ([tool.ruff] or ruff.toml) to enable it"
        return "ok", {"venv": venv, "deps": "", "tools": "python -m pip install --quiet ruff", "run": "ruff check ."}
    if stage == "build":
        if "pyproject.toml" not in top:
            return "skip", "no build convention: add pyproject.toml to build a distribution"
        return "ok", {"venv": venv, "deps": "", "tools": "python -m pip install --quiet build", "run": "python -m build"}
    if not any(n.startswith("tests/") for n in names):
        return "skip", "no test convention: add a tests/ directory"
    run = "python -m pytest -q" if "pytest" in text else "python -m unittest discover -s tests"
    return "ok", {"venv": venv, "deps": deps, "tools": "", "run": run}


def python(source: Path, stage: str, options: dict):
    """Python convention: an isolated venv, dependencies from the tracked manifest, standard tools."""
    kind, value = python_parts(source, stage)
    if kind == "skip":
        return _skip(value)
    body = " && ".join(part for part in (value["deps"], value["tools"], value["run"]) if part)
    return {"mode": "convention", "argv": ["bash", "-ec", f"{value['venv']} && {body}"]}


def node_parts(source: Path, stage: str):
    """Pieces of the Node convention: ('skip', reason) or ('ok', {prep, run})."""
    names = _tracked_names(source)
    if "package.json" not in names or "package-lock.json" not in names:
        _fail("Node convention: commit package.json and package-lock.json at the repository root")
    try:
        scripts = json.loads((source / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    except (ValueError, AttributeError):
        _fail("Node convention: package.json is not valid JSON")
    if not isinstance(scripts, dict):
        _fail("Node convention: package.json scripts must be an object")
    wanted = {"lint": ("lint", "typecheck"), "test": ("test",), "build": ("build",)}[stage]
    script = next((name for name in wanted if name in scripts), None)
    if script is None:
        return "skip", f"no {stage} convention: add a package.json script named {' or '.join(wanted)}"
    return "ok", {"prep": "npm ci --no-audit --no-fund", "run": "npm test" if script == "test" else f"npm run {script}"}


def node(source: Path, stage: str, options: dict):
    """Node convention: npm ci from the lockfile, then the package.json script of the stage."""
    kind, value = node_parts(source, stage)
    if kind == "skip":
        return _skip(value)
    return {"mode": "convention", "argv": ["bash", "-ec", f"{value['prep']} && {value['run']}"]}


def resolve(ecosystem: str, stage: str, source: Path, options: dict):
    if stage not in SCRIPT:
        _fail("unsupported stage")
    scripted = _script(source, stage)
    if scripted is not None:
        return scripted
    if ecosystem == "node":
        return node(source, stage, options)
    if ecosystem == "python":
        return python(source, stage, options)
    _fail("unsupported ecosystem")


if __name__ == "__main__":
    print(json.dumps(resolve(sys.argv[1], sys.argv[2], Path(sys.argv[3]), json.loads(sys.argv[4]))))
