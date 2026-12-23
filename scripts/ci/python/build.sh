#!/usr/bin/env bash
# Python distribution build, with the build tool in a venv (a machine's python3 may have no pip).
set -euo pipefail
python3 -m venv .venv && . .venv/bin/activate
pip install --quiet build
python -m build
