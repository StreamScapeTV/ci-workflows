#!/usr/bin/env bash
# Shared part of every scripts/ci/<kind>/quality.sh (docs/convention-ci.md, "Quality stage"). Sourced, never run.
# The kind script calls quality_common <PMD CPD languages>, then quality_run for its own analyzers, then
# quality_finish. Each analyzer writes ${CI_QUALITY_OUT:-.quality}/<analyzer>.sarif; summary.json lists them all.
# A tool that is not installed is skipped with a line saying so. Findings never fail the stage; only a tool that
# crashed (an exit code outside the analyzer's list, or output that cannot be read) makes quality_finish exit 1.

QUALITY_HELPERS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
QUALITY_OUT="${CI_QUALITY_OUT:-.quality}"
mkdir -p "${QUALITY_OUT}/raw"
QUALITY_OUT="$(cd "${QUALITY_OUT}" && pwd)"
rm -f "${QUALITY_OUT}"/*.sarif "${QUALITY_OUT}/summary.json" "${QUALITY_OUT}/report.json" "${QUALITY_OUT}"/raw/*
# The start of the analysis: observed_at of the runs in report.json (quality_runs.py).
CI_QUALITY_STARTED_AT="${CI_QUALITY_STARTED_AT:-$(python3 -c 'import time; print(time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))')}"
export CI_QUALITY_STARTED_AT

# quality_record <analyzer> <ran|skipped|crashed> <version> <exit code> <format> <note>
quality_record() {
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" "${QUALITY_PART:-}" "$6" \
    >> "${QUALITY_OUT}/raw/runs.tsv"
}

# quality_run <analyzer> <format> <exit codes that mean "ran" | any> <tool command...> -- <arguments...>
# The tool command is also asked for its --version. Standard output goes to raw/<analyzer>.out; a SARIF tool
# may instead write <analyzer>.sarif itself. QUALITY_PART=<name> runs one part of an analyzer (CPD per language).
quality_run() {
  local name="$1" format="$2" ok="$3" tool code=0 version raw
  tool=("$4")
  shift 4
  while test $# -gt 0 && test "$1" != "--"; do tool+=("$1"); shift; done
  test $# -gt 0 && shift
  if ! command -v "${tool[0]}" >/dev/null 2>&1; then
    echo "quality: ${name} skipped (${tool[0]} is not installed)"
    quality_record "${name}" skipped "" "" "${format}" "${tool[0]} is not installed"
    return 0
  fi
  version="$({ "${tool[@]}" --version 2>/dev/null || "${tool[@]}" version 2>/dev/null; } | head -n 1)" || true
  raw="${QUALITY_OUT}/raw/${name}${QUALITY_PART:+.${QUALITY_PART}}.out"
  echo "quality: ${name}${QUALITY_PART:+ (${QUALITY_PART})} running (${version:-version unknown})"
  "${tool[@]}" "$@" > "${raw}" || code=$?
  if test "${ok}" = any || [[ " ${ok} " == *" ${code} "* ]]; then
    quality_record "${name}" ran "${version}" "${code}" "${format}" ""
  else
    echo "quality: ${name} crashed (exit ${code})" >&2
    quality_record "${name}" crashed "${version}" "${code}" "${format}" "exit ${code}"
  fi
}

# quality_config <file...>: prints the first file that exists in the project; fails when none does.
quality_config() {
  local file
  for file in "$@"; do test -f "${file}" && { echo "${file}"; return 0; }; done
  return 1
}

# quality_common <PMD CPD language...>: lizard, PMD CPD, osv-scanner and gitleaks over the tracked files.
quality_common() {
  local files="${QUALITY_OUT}/raw/files.txt" mode=git language
  if ! git ls-files > "${files}" 2>/dev/null; then
    mode=dir
    find . -type f -not -path '*/.*' -not -path '*/node_modules/*' -not -path '*/build/*' > "${files}"
  fi
  quality_run lizard lizard "0 1" lizard -- --warnings_only --input_file "${files}"
  for language in "$@"; do
    QUALITY_PART="${language}" quality_run cpd cpd-xml "0 4 5" pmd -- cpd --language "${language}" \
      --minimum-tokens 100 --format xml --file-list "${files}" --no-fail-on-violation
  done
  quality_run osv sarif "0 1 128" osv-scanner -- scan source --recursive --format sarif .
  quality_run gitleaks sarif "0" gitleaks -- "${mode}" --redact --no-banner --exit-code 0 \
    --report-format sarif --report-path "${QUALITY_OUT}/gitleaks.sarif" .
}

# quality_finish: SARIF conversion, fingerprints and summary.json (scripts/ci/quality_sarif.py).
quality_finish() {
  python3 "${QUALITY_HELPERS}/quality_sarif.py" finish --out "${QUALITY_OUT}" --root "${PWD}"
}
