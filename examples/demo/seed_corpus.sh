#!/usr/bin/env bash
# ./seed_corpus.sh <demo-dir>
#
# Loads a sample corpus into the demo's record file: Claude Code transcripts are
# copied into <demo-dir>/corpus and mined there by `alr-emit-claude backfill`,
# always with `--agent-id demo-dev`, so no user name reaches a record. Then the
# demo plan's records (plan_records.jsonl) are added: made up, metered, tagged
# with the demo plan's project and tasks, for the earned-value steps.
#
# The record file must be empty (run the reset in README.md to seed again).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && printf '%s\n' "$PWD")"
# shellcheck source=demo_env.sh
. "$HERE/demo_env.sh"

demo_env "${1:-}"

# ---------------------------------------------------------------- CORPUS HOOK
# Which transcripts the demo shows. For now: the repository's synthetic Claude
# Code fixtures (fixtures/README.md describes them; no real content).
# Later: set ALR_DEMO_CORPUS to the directory of the exported demo corpus once it
# exists. It must be laid out as Claude Code keeps transcripts
# (<root>/<project>/<session>.jsonl, subagents under <session>/subagents/);
# every directory directly under it is copied in and mined the same way. It is
# only read. It must be an absolute path; a plain directory under your home, such
# as <home>/tmp/demo-corpus, is fine, but a home itself, a directory above one and
# a home's dot-directory (<home>/.claude, <home>/.alr-emit, any <home>/.<name>)
# are refused before anything in them is read, and so is a corpus that holds a
# symbolic link.
# ------------------------------------------------------------------------------
FIXTURES="$(cd "$HERE/../.." && printf '%s\n' "$PWD")/fixtures/claude-code"
if [ -n "${ALR_DEMO_CORPUS:-}" ]; then
    # Never your real transcripts or records: resolved, then judged, before
    # anything under it is read.
    case "$ALR_DEMO_CORPUS" in
        /*) ;;
        *) demo_fail "ALR_DEMO_CORPUS must be an absolute path: $ALR_DEMO_CORPUS" ;;
    esac
    ALR_DEMO_CORPUS="$(demo_resolve "$ALR_DEMO_CORPUS")" \
        || demo_fail "cannot resolve ALR_DEMO_CORPUS (python3 is required)"
    demo_refuse_home_files "$ALR_DEMO_CORPUS" "ALR_DEMO_CORPUS"
    [ -d "$ALR_DEMO_CORPUS" ] || demo_fail "ALR_DEMO_CORPUS is not a directory: $ALR_DEMO_CORPUS"
    # A link could lead the copy back into a home's dot-directory.
    if [ -n "$(find "$ALR_DEMO_CORPUS" -type l -print | head -n 1)" ]; then
        demo_fail "ALR_DEMO_CORPUS may not hold a symbolic link: $ALR_DEMO_CORPUS"
    fi
    SOURCES=("$ALR_DEMO_CORPUS"/*/)
else
    SOURCES=("$FIXTURES/multi-turn/demo-project" "$FIXTURES/subagent-layout/demo-project")
fi

demo_require_setup
if [ -s "$ALR_EMIT_SINK" ]; then
    demo_fail "the demo record file already holds records; reset the demo to seed again"
fi

CORPUS="$DEMO_DIR/corpus"
rm -rf "$CORPUS"
mkdir -p "$CORPUS"
n=0
for src in "${SOURCES[@]}"; do
    [ -d "$src" ] || demo_fail "no corpus directory: $src"
    n=$((n + 1))
    # numbered, so two projects of the same name do not collide
    cp -R "${src%/}" "$CORPUS/project-$n"
done

echo "== alr-emit-claude --agent-id $DEMO_AGENT backfill (the sample corpus)"
alr-emit-claude --agent-id "$DEMO_AGENT" --sink "$ALR_EMIT_SINK" backfill "$CORPUS"
# The records the earned-value steps of ./show.sh read: made up, metered, by demo-dev,
# each tagged project:demo-app and a task: of the demo's plan (plan.json).
echo "== the demo plan's records (plan_records.jsonl: tagged project:demo-app)"
cat "$HERE/plan_records.jsonl" >> "$ALR_EMIT_SINK"
echo "== alr check"
alr check --home "$HOME"
