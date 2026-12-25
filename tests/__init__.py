
import os

# Lint is switched off in CI (owner, 10 Dec 2026); the tests keep covering the lint stage as it works when switched on.
os.environ.setdefault("CIW_LINT_ENABLED", "1")
# A job that runs this suite has its own register of secrets; the tests' made-up values never go into it.
os.environ.pop("CI_LOG_SECRETS_FILE", None)
