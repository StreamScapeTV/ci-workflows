#!/usr/bin/env bash
# Installs the quality analyzers a machine lacks (docs/convention-ci.md, "Quality stage"), the same way on a hosted
# runner and on a developer machine, Linux or macOS (amd64/arm64): the pinned downloads of quality-tools.tsv, each
# checked against its sha256, into <cache>/<tool>-<version>/ with a bin/ folder; <cache> is
# ${CI_QUALITY_TOOLS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ci-quality-tools}. A tool installed before is reused. No sudo,
# no system package manager; lizard (Python) goes into a venv there. Sourced by quality-common.sh and
# swift-lint.sh, or run:
#   quality-tools.sh install <tool...>   installs them, prints the bin folder of each (a failure only prints a note)
# CI_QUALITY_TOOLS_TABLE names another table (tests).

QUALITY_TOOLS_HELPERS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# What quality_run installs when it is missing; PMD needs a Java the machine must bring, so it is installed on request.
QUALITY_TOOLS_AUTO="lizard osv-scanner gitleaks"
QUALITY_TOOL_BIN=""
QUALITY_TOOL_ERROR=""

_qt_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d ' ' -f 1; else shasum -a 256 "$1" | cut -d ' ' -f 1; fi
}

_qt_platform() {
  local os arch
  case "$(uname -s)" in Linux) os=linux ;; Darwin) os=darwin ;; *) os="$(uname -s)" ;; esac
  case "$(uname -m)" in x86_64 | amd64) arch=amd64 ;; arm64 | aarch64) arch=arm64 ;; *) arch="$(uname -m)" ;; esac
  echo "${os}_${arch}"
}

# _qt_install <tool> <platform> <rows file> <folder>: downloads and installs the rows into the folder.
_qt_install() {
  local tool="$1" platform="$2" rows="$3" dest="$4" version kind url sha file got n=0 wheels=()
  mkdir -p "${dest}/bin" "${dest}/download"
  while IFS=$'\t' read -r _ version _ kind url sha; do
    n=$((n + 1))
    mkdir -p "${dest}/download/${n}"
    file="${dest}/download/${n}/${url##*/}"
    curl -fsSL --retry 3 -o "${file}" "${url}" || { QUALITY_TOOL_ERROR="download of ${url##*/} failed"; return 1; }
    got="$(_qt_sha256 "${file}")"
    if test "${got}" != "${sha}"; then QUALITY_TOOL_ERROR="checksum mismatch for ${url##*/}"; return 1; fi
    case "${kind}" in
      file) mv "${file}" "${dest}/bin/${tool}"; chmod +x "${dest}/bin/${tool}" ;;
      tgz) tar -xzf "${file}" -C "${dest}/bin" "${tool}" || { QUALITY_TOOL_ERROR="${url##*/} cannot be unpacked"; return 1; } ;;
      unzip) unzip -q -j "${file}" "${tool}" -d "${dest}/bin" && chmod +x "${dest}/bin/${tool}" \
             || { QUALITY_TOOL_ERROR="${url##*/} cannot be unpacked"; return 1; } ;;
      deb) dpkg-deb -x "${file}" "${dest}/root" || { QUALITY_TOOL_ERROR="${url##*/} cannot be unpacked"; return 1; } ;;
      zip) unzip -q "${file}" -d "${dest}" \
             && printf '#!/bin/sh\nexec "%s/%s-bin-%s/bin/%s" "$@"\n' "${dest}" "${tool}" "${version}" "${tool}" > "${dest}/bin/${tool}" \
             && chmod +x "${dest}/bin/${tool}" || { QUALITY_TOOL_ERROR="${url##*/} cannot be unpacked"; return 1; } ;;
      wheel) wheels+=("${file}") ;;
    esac
  done < "${rows}"
  if test "${#wheels[@]}" -gt 0; then
    python3 -m venv "${dest}/venv" && "${dest}/venv/bin/pip" install --quiet --no-index --no-deps "${wheels[@]}" \
      && ln -s "../venv/bin/${tool}" "${dest}/bin/${tool}" || { QUALITY_TOOL_ERROR="pip install of ${tool} failed"; return 1; }
  fi
  rm -rf "${dest}/download"
  test -x "${dest}/bin/${tool}" || { QUALITY_TOOL_ERROR="${tool} is missing after the install"; return 1; }
  : > "${dest}/.ok"
}

# quality_tool_install <tool>: puts the pinned tool on PATH (QUALITY_TOOL_BIN is its bin folder). On failure it prints
# one line saying why, sets QUALITY_TOOL_ERROR and returns 1; the quality stage skips the analyzer, lint fails.
quality_tool_install() {
  local tool="$1" platform table rows version dest
  QUALITY_TOOL_BIN="" QUALITY_TOOL_ERROR=""
  platform="$(_qt_platform)"
  table="${CI_QUALITY_TOOLS_TABLE:-${QUALITY_TOOLS_HELPERS}/quality-tools.tsv}"
  rows="$(mktemp "${TMPDIR:-/tmp}/quality-tools.XXXXXX")"
  awk -F '\t' -v t="${tool}" -v p="${platform}" '$1 == t && ($3 == p || $3 == "any")' "${table}" > "${rows}"
  if ! test -s "${rows}"; then QUALITY_TOOL_ERROR="no build for ${platform}"; rm -f "${rows}"
  else
    version="$(cut -f 2 "${rows}" | head -n 1)"
    dest="${CI_QUALITY_TOOLS_DIR:-${XDG_CACHE_HOME:-${HOME}/.cache}/ci-quality-tools}/${tool}-${version}"
    if ! test -f "${dest}/.ok"; then
      rm -rf "${dest}"
      _qt_install "${tool}" "${platform}" "${rows}" "${dest}" 2>/dev/null || { rm -rf "${dest}"; test -n "${QUALITY_TOOL_ERROR}" || QUALITY_TOOL_ERROR="install failed"; }
    fi
    rm -f "${rows}"
    if test -f "${dest}/.ok"; then QUALITY_TOOL_BIN="${dest}/bin"; PATH="${QUALITY_TOOL_BIN}:${PATH}"; export PATH; return 0; fi
  fi
  echo "quality: ${tool} not installed: ${QUALITY_TOOL_ERROR}"
  return 1
}

if test "${BASH_SOURCE[0]}" = "$0"; then
  set -uo pipefail
  if test "${1:-}" != install; then echo "usage: quality-tools.sh install <tool...>" >&2; exit 2; fi
  shift
  for tool in "$@"; do quality_tool_install "${tool}" >&2 && echo "${QUALITY_TOOL_BIN}"; done
  exit 0
fi
