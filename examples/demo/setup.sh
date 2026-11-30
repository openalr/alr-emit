#!/usr/bin/env bash
# ./setup.sh <demo-dir> [--wheel FILE | --checkout DIR] [--python PYTHON]
#
# Builds an isolated demo home under <demo-dir> (see demo_env.sh): a virtual
# environment with alr-emit installed, Claude Code's hooks and commands installed
# into the demo HOME by `alr install claude-code --yes`, then `alr check`.
#
#   --wheel FILE     install alr-emit from this wheel
#   --checkout DIR   build a wheel from this source checkout first (default: the
#                    checkout this script is in); PYTHON must already have the
#                    build backend, hatchling, installed
#   --python PYTHON  the interpreter for the virtual environment (default: python3)
#
# Nothing is downloaded: pip runs with --no-index, and the build backend is never
# fetched. pip also runs `rustc --version` when a rustup rustc is on PATH. Rustup
# fetches a toolchain only for one that is selected and missing, and demo_env.sh
# sets RUSTUP_AUTO_INSTALL=0 so that fetch fails instead (rustup 1.28.1 or later).
# The home you run it from is never written: every location alr uses points into
# <demo-dir>. Running it again on the same <demo-dir> reinstalls and reapplies.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && printf '%s\n' "$PWD")"
# shellcheck source=demo_env.sh
. "$HERE/demo_env.sh"

demo_env "${1:-}"
shift

WHEEL=""
CHECKOUT="$(cd "$HERE/../.." && printf '%s\n' "$PWD")"
PYTHON=python3
while [ $# -gt 0 ]; do
    case "$1" in
        --wheel) [ $# -ge 2 ] || demo_fail "--wheel needs a file"; WHEEL="$2"; shift 2 ;;
        --checkout) [ $# -ge 2 ] || demo_fail "--checkout needs a directory"; CHECKOUT="$2"; shift 2 ;;
        --python) [ $# -ge 2 ] || demo_fail "--python needs an interpreter"; PYTHON="$2"; shift 2 ;;
        *) demo_fail "unknown argument: $1" ;;
    esac
done
if [ -n "$WHEEL" ] && [ ! -f "$WHEEL" ]; then
    demo_fail "no such wheel: $WHEEL"
fi

# A directory that holds anything but an earlier demo is refused: a reset deletes it.
if [ -d "$DEMO_DIR" ] && [ ! -f "$DEMO_DIR/$DEMO_MARKER" ] \
        && [ -n "$(ls -A "$DEMO_DIR")" ]; then
    demo_fail "$DEMO_DIR is not empty and holds no demo; pick a new directory"
fi
mkdir -p "$DEMO_DIR" "$HOME" "$ALR_EMIT_HOME" "$DEMO_PROJECT" "$XDG_CONFIG_HOME"
: > "$DEMO_DIR/$DEMO_MARKER"
# an empty record file, so `alr check` reads it before any record exists
[ -e "$ALR_EMIT_SINK" ] || : > "$ALR_EMIT_SINK"

echo "== creating the demo's virtual environment"
if [ ! -x "$DEMO_DIR/venv/bin/python" ]; then
    "$PYTHON" -m venv "$DEMO_DIR/venv"
fi
if [ -z "$WHEEL" ]; then
    echo "== building an alr-emit wheel from the checkout (hatchling, nothing fetched)"
    "$PYTHON" -m hatchling build -h > /dev/null 2>&1 \
        || demo_fail "--checkout needs hatchling installed for $PYTHON (or pass --wheel FILE)"
    DIST="$DEMO_DIR/dist"
    rm -rf "$DIST"
    mkdir -p "$DIST"
    (cd "$CHECKOUT" && "$PYTHON" -m hatchling build -t wheel -d "$DIST" > /dev/null) \
        || demo_fail "could not build a wheel from the checkout"
    BUILT=("$DIST"/alr_emit-*.whl)
    [ "${#BUILT[@]}" -eq 1 ] && [ -f "${BUILT[0]}" ] \
        || demo_fail "the build left no single alr-emit wheel in the demo's dist directory"
    WHEEL="${BUILT[0]}"
fi
echo "== installing alr-emit (offline)"
"$DEMO_DIR/venv/bin/python" -m pip install --quiet --no-index --no-deps \
    --force-reinstall "$WHEEL"

echo "== alr install claude-code --yes (into the demo home)"
alr install claude-code --yes --home "$HOME"
echo "== alr check"
alr check --home "$HOME"
echo "demo ready: $DEMO_DIR"
