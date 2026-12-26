#!/usr/bin/env bash
# Sourced helper: a lock between jobs that run at once in one folder (the lint job and another job on a machine) and share one
# workspace directory (node_modules, .venv). A lock is a directory made with mkdir (atomic, also on macOS where there is
# no flock); it holds the pid of its owner, so the lock of a process that died is taken over. Bash 3.2 compatible.
ci_lock_dir() { printf '%s/ci-%s.lock' "$(git rev-parse --git-dir 2>/dev/null || echo "${TMPDIR:-/tmp}")" "$1"; }

ci_lock() { # <name>: wait for the lock (at most CI_LOCK_WAIT seconds, default 1800), then hold it
  local dir pid waited=0
  dir="$(ci_lock_dir "$1")"
  until mkdir "${dir}" 2>/dev/null; do
    pid="$(cat "${dir}/pid" 2>/dev/null || true)"
    if test -n "${pid}" && ! kill -0 "${pid}" 2>/dev/null; then rm -rf "${dir}"; continue; fi
    sleep 1; waited=$((waited + 1))
    if test "${waited}" -ge "${CI_LOCK_WAIT:-1800}"; then echo "timed out waiting for the lock ${1}" >&2; return 1; fi
  done
  echo "$$" > "${dir}/pid"
}

ci_unlock() { rm -rf "$(ci_lock_dir "$1")"; }
