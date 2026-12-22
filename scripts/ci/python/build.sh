#!/usr/bin/env bash
# Python distribution build.
set -euo pipefail
python3 -m pip install --quiet build
python3 -m build
