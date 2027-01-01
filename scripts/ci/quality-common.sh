#!/usr/bin/env bash
# Shared part of every scripts/ci/<kind>/quality.sh (docs/convention-ci.md, "Quality stage"). Sourced, never run.
# The kind script calls quality_common <PMD CPD languages>, then quality_run for its own analyzers, then
# quality_finish. Each analyzer writes ${CI_QUALITY_OUT:-.quality}/<analyzer>.sarif; summary.json lists them all.
# lizard and osv-scanner are installed when missing (quality-tools.sh: pinned, checksummed, cached per user).
# A tool that is not installed is skipped with a line saying so. Findings never fail the stage; only a tool that
# crashed (an exit code outside the analyzer's list, or output that cannot be read) makes quality_finish exit 1.

QUALITY_HELPERS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "${QUALITY_HELPERS}/quality-tools.sh"
QUALITY_OUT="${CI_QUALITY_OUT:-.quality}"
mkdir -p "${QUALITY_OUT}/raw"
QUALITY_OUT="$(cd "${QUALITY_OUT}" && pwd)"
rm -f "${QUALITY_OUT}"/*.sarif "${QUALITY_OUT}/summary.json" "${QUALITY_OUT}/report.json" "${QUALITY_OUT}"/raw/*
# The start of the analysis: observed_at of the runs in report.json (quality_runs.py).
CI_QUALITY_STARTED_AT="${CI_QUALITY_STARTED_AT:-$(python3 -c 'import time; print(time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))')}"
export CI_QUALITY_STARTED_AT

# Every analyzer reads only the repository's tracked files (docs/convention-ci.md, "Quality stage"), never agent
# worktrees under .worktrees/ or another git-ignored path. QUALITY_FILES lists them (git ls-files); outside a Git
# repository (QUALITY_GIT=0) it lists every file but hidden, node_modules and build folders.
QUALITY_FILES="${QUALITY_OUT}/raw/files.txt"
QUALITY_GIT=1
if ! git -c core.quotePath=false ls-files > "${QUALITY_FILES}" 2>/dev/null; then
  QUALITY_GIT=0
  find . -type f -not -path '*/.*' -not -path '*/node_modules/*' -not -path '*/build/*' | sed 's#^\./##' \
    > "${QUALITY_FILES}"
fi

# Tests, fixtures and test support are no app code: lizard and PMD CPD do not measure them (CW#1340). The one list.
QUALITY_TEST_PATHS='(^|/)(tests?|integration_test|test_driver|test_kit|fixtures|testFixtures|__tests__|__mocks__)/'
QUALITY_TEST_PATHS+='|(^|/)([^/]*Tests|(android|common|jvm|ios|unit|instrumented)Test)/|(^|/)(test_[^/]*\.py|conftest\.py)$'
QUALITY_TEST_PATHS+='|_test\.(dart|go|py)$|\.(test|spec)\.[cm]?[jt]sx?$'
# What lizard reads: it takes a file of an unknown ending, a picture too, for C.
QUALITY_SOURCE_PATHS='\.(c|h|cc|cpp|cxx|hpp|m|mm|cs|dart|go|java|kt|kts|js|cjs|mjs|jsx|ts|cts|mts|tsx|vue|php|py|rb|rs|scala|swift|lua)$'
QUALITY_MEASURED="${QUALITY_OUT}/raw/measured.txt"
grep -Ev "${QUALITY_TEST_PATHS}" "${QUALITY_FILES}" > "${QUALITY_MEASURED}" || true

# quality_tracked [--tops] <name pattern...>: the tracked files whose name matches a pattern (for example '*.py'),
# one per line; with --tops their top-level folders instead (a file at the root stays itself), for a tool whose own
# configuration excludes files only while it walks a folder.
quality_tracked() {
  local tops=0 file pattern
  if test "${1:-}" = --tops; then tops=1; shift; fi
  while IFS= read -r file; do
    for pattern in "$@"; do
      # shellcheck disable=SC2053 # the pattern is a glob
      if [[ "${file##*/}" == ${pattern} ]]; then
        if test "${tops}" = 1 && [[ "${file}" == */* ]]; then echo "${file%%/*}"; else echo "${file}"; fi
        break
      fi
    done
  done < "${QUALITY_FILES}" | awk '!seen[$0]++'
}

# quality_ignored: the paths a folder-walking tool must skip, one per line (a folder ends with /): .worktrees/ and
# every git-ignored path. For a tool that cannot take a file list.
quality_ignored() {
  { echo .worktrees/
    if test "${QUALITY_GIT}" = 1; then git -c core.quotePath=false ls-files --others --ignored --exclude-standard --directory; fi
  } | awk '!seen[$0]++'
}

# quality_run_tracked [--tops] <analyzer> <format> <ok> "<name pattern...>" <tool command...> -- <arguments...>
# quality_run with the analyzer's input limited to the tracked files. In the arguments @files stands for the tracked
# files whose name matches a pattern (quality_tracked), @files, for them joined by commas in one argument, and
# @ignored:<flag> for <flag> <path> per quality_ignored path. With @files and no such file the analyzer is skipped.
quality_run_tracked() {
  local tops=() name format ok what patterns files=() args=() arg path line
  if test "$1" = --tops; then tops=(--tops); shift; fi
  name="$1" format="$2" ok="$3" what="$4"
  shift 4
  while test $# -gt 0 && test "$1" != "--"; do args+=("$1"); shift; done
  args+=(--)
  test $# -gt 0 && shift
  if test -n "${what}"; then
    read -r -a patterns <<< "${what}"
    while IFS= read -r line; do files+=("${line}"); done < <(quality_tracked ${tops[@]+"${tops[@]}"} "${patterns[@]}")
  fi
  for arg in "$@"; do
    case "${arg}" in
      @files | @files,)
        if test "${#files[@]}" = 0; then
          echo "quality: ${name} skipped (no tracked ${what})"
          quality_record "${name}" skipped "" "" "${format}" "no tracked ${what}"
          return 0
        fi
        if test "${arg}" = @files; then args+=("${files[@]}"); else args+=("$(IFS=,; echo "${files[*]}")"); fi ;;
      @ignored:*)
        while IFS= read -r path; do args+=("${arg:9}" "${path}"); done < <(quality_ignored) ;;
      *) args+=("${arg}") ;;
    esac
  done
  quality_run "${name}" "${format}" "${ok}" "${args[@]}"
}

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
  if ! command -v "${tool[0]}" >/dev/null 2>&1 && [[ " ${QUALITY_TOOLS_AUTO} " == *" ${tool[0]} "* ]]; then
    quality_tool_install "${tool[0]}" || true
  fi
  if ! command -v "${tool[0]}" >/dev/null 2>&1; then
    echo "quality: ${name} skipped (${tool[0]} is not installed)"
    quality_record "${name}" skipped "" "" "${format}" "${tool[0]} is not installed"
    return 0
  fi
  version="$({ "${tool[@]}" --version 2>/dev/null || "${tool[@]}" version 2>/dev/null; } | grep -Eo '[0-9]+(\.[0-9]+)+' | head -n 1)" || true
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

# quality_cpd <PMD CPD language>: CPD over the measured files. For Dart it reads a view of them (cpd_dart_view.py) in a
# temporary folder, whose path is taken out of the report again.
quality_cpd() {
  local list="${QUALITY_MEASURED}" view="" raw="${QUALITY_OUT}/raw/cpd.$1.out"
  if test "$1" = dart; then
    view="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/cpd-view.XXXXXX")" && pwd -P)"
    list="${view}.files"
    python3 "${QUALITY_HELPERS}/cpd_dart_view.py" "${QUALITY_MEASURED}" "${view}" > "${list}"
  fi
  QUALITY_PART="$1" quality_run cpd cpd-xml "0 4 5" pmd -- cpd --language "$1" \
    --minimum-tokens 100 --format xml --file-list "${list}" --no-fail-on-violation
  if test -n "${view}"; then
    if test -f "${raw}"; then sed "s#${view}/##g" "${raw}" > "${raw}.tmp" && mv "${raw}.tmp" "${raw}"; fi
    rm -rf "${view}" "${list}"
  fi
}

# quality_common <PMD CPD language...>: lizard and PMD CPD over the measured files, osv-scanner over the tracked ones.
# osv-scanner walks the folder but skips the git-ignored paths itself.
quality_common() {
  local language source="${QUALITY_OUT}/raw/source.txt"
  grep -E "${QUALITY_SOURCE_PATHS}" "${QUALITY_MEASURED}" > "${source}" || true
  if test -s "${source}"; then  # lizard with an empty list walks the folder
    quality_run lizard lizard "0 1" lizard -- --warnings_only --input_file "${source}"
  else
    quality_record lizard skipped "" "" lizard "no source file to measure"
  fi
  for language in "$@"; do quality_cpd "${language}"; done
  quality_run osv sarif "0 1 128" osv-scanner -- scan source --recursive --format sarif .
}

# quality_finish: SARIF conversion, fingerprints and summary.json (scripts/ci/quality_sarif.py).
# A finding in a file that is not tracked (one a tool found by walking a tracked folder) is dropped there.
quality_finish() {
  local tracked=()
  if test "${QUALITY_GIT}" = 1; then tracked=(--tracked "${QUALITY_FILES}"); fi
  python3 "${QUALITY_HELPERS}/quality_sarif.py" finish --out "${QUALITY_OUT}" --root "${PWD}" ${tracked[@]+"${tracked[@]}"}
}
