#!/usr/bin/env bash
# Sourced helper: `npm ci` once per job (docs/convention-ci.md, "One pipeline job"). The stages of a pipeline job (lint, build,
# test) share node_modules: the first one installs, the others find node_modules current and skip the install. Current means
# a stamp written after a successful install matches the lockfile, package.json and the Node version; a node_modules a
# person installed (no stamp) or an older lockfile is installed again. A stage run alone installs as before.
. "$(dirname "${BASH_SOURCE[0]}")/ci-lock.sh"
ci_npm_stamp() { { cksum package-lock.json package.json; node --version; } 2>/dev/null | tr '\n' ' '; }
ci_npm_install() {
  ci_lock npm || return 1
  if test -d node_modules && test "$(cat node_modules/.ci-install-stamp 2>/dev/null)" = "$(ci_npm_stamp)"; then
    echo "node_modules is current: npm ci skipped"
  else
    npm ci --no-audit --no-fund && ci_npm_stamp > node_modules/.ci-install-stamp
  fi
  local code=$?; ci_unlock npm; return "${code}"
}
