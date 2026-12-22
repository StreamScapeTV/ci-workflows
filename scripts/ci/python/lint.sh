#!/usr/bin/env bash
# Python lint.
set -euo pipefail
pipx run ruff check .
