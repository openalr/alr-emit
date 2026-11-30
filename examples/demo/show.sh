#!/usr/bin/env bash
# ./show.sh <demo-dir> [STEP...]
#
# The on-camera steps, in order. Each step prints a one-line caption, the command
# it runs, then the command's own output. With no STEP every step runs; name step
# numbers (./show.sh <demo-dir> 3 7) to run only those, for a take at a time.
# `./show.sh <demo-dir> --list` prints the captions only.
#
# Every step is safe to show: no path outside the demo directory appears, and the
# only name on screen is demo-dev. The steps never touch anything on the
# off-camera list in README.md.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && printf '%s\n' "$PWD")"
# shellcheck source=demo_env.sh
. "$HERE/demo_env.sh"

demo_env "${1:-}"
shift
demo_require_setup
# Every path a step names is relative to the demo directory.
cd "$DEMO_DIR"

SESSION=demo-session-0001
TAG=demo:walkthrough
USER_CONFIG="$XDG_CONFIG_HOME/openalr/config.toml"
# The earned-value steps: the plan seed_corpus.sh's tagged records belong to. Paths
# are relative to the demo directory, so none on screen is absolute.
PLAN_PROJECT=demo-app
PLAN_FILE=out/plan.json
RECORDS=alr-home/records.jsonl

CAPTIONS=(
    ""
    "Which alr this is."
    "Every record in the demo's record file reads cleanly."
    "Tokens and cost by day, from the records alone."
    "The same records, by model."
    "Tag a whole session after the fact."
    "The tag splits the bill."
    "Grade the last request, 1 to 5."
    "Inside Claude Code, /alr-help answers before any model turn."
    "The dashboard, built with every id and tag value redacted."
    "Under the managed profile, /alr-help marks the locked verbs."
    "Under the managed profile, metering cannot be turned off."
    "Plan the work: a budget per task, dated around today (UTC days)."
    "Spend by task, from the records' task: tags."
    "Accept the finished task, with a grade."
    "Earned value: the plan against the spend, as of now."
    "The dashboard again: its Earned value screen now shows the plan."
)
LAST=$((${#CAPTIONS[@]} - 1))

caption() {
    echo
    echo "== Step $1: ${CAPTIONS[$1]}"
}

# Print the command, then run it.
run() {
    echo "\$ $*"
    "$@"
}

# What Claude Code's UserPromptSubmit hook prints for an in-session command, shown
# as the reply text the session displays. The hook is the one `alr install` wired in.
in_session() {
    echo "> $1"
    printf '{"hook_event_name":"UserPromptSubmit","session_id":"%s","cwd":"%s","prompt":"%s"}' \
        "$SESSION" "$DEMO_PROJECT" "$1" \
        | alr hook claude-code-tag \
        | python -I "$HERE/hook_reply.py"
}

# Run "$@" with the demo's user config set to the managed profile, then put the
# config back as it was (the demo stays personal between steps).
with_managed() {
    local saved=""
    mkdir -p "$(dirname "$USER_CONFIG")"
    if [ -f "$USER_CONFIG" ]; then
        saved="$DEMO_DIR/config.toml.personal"
        cp "$USER_CONFIG" "$saved"
    fi
    echo 'profile = "managed"' > "$USER_CONFIG"
    local status=0
    "$@" || status=$?
    if [ -n "$saved" ]; then
        mv "$saved" "$USER_CONFIG"
    else
        rm -f "$USER_CONFIG"
    fi
    return "$status"
}

# The redacted dashboard, built afresh in out/dashboard.
dashboard() {
    mkdir -p out
    rm -rf out/dashboard
    mkdir out/dashboard
    run alr dashboard --redact --tz utc --out out/dashboard
}

# The demo's plan file, written to $PLAN_FILE with its tasks dated around today (UTC).
# Off screen: the command names the kit's own directory, which is not the demo's.
dated_plan() {
    mkdir -p out
    python -I "$HERE/dated_plan.py" "$HERE/plan.json" "$PLAN_FILE"
}

step() {
    case "$1" in
        1) caption 1; run alr --version ;;
        2) caption 2; run alr check --home home ;;
        3) caption 3; run alr summary --tz utc ;;
        4) caption 4; run alr summary --tz utc --by model ;;
        5) caption 5; run alr tag --session last "$TAG" --by "$DEMO_AGENT" ;;
        6) caption 6; run alr summary --tz utc --by tag ;;
        7) caption 7; run alr grade last 5 --grader "$DEMO_AGENT" ;;
        8) caption 8; in_session /alr-help ;;
        9) caption 9; dashboard ;;
        10) caption 10; with_managed in_session /alr-help ;;
        11) caption 11; with_managed in_session "/alr-ctl stop" ;;
        12) caption 12
            dated_plan
            run alr plan new --project "$PLAN_PROJECT" --basis metered --from "$PLAN_FILE" \
                --by "$DEMO_AGENT" --file "$RECORDS" ;;
        13) caption 13; run alr summary --tz utc --by task ;;
        14) caption 14
            run alr accept --project "$PLAN_PROJECT" --task "$PLAN_PROJECT:design" --grade 4 \
                --by "$DEMO_AGENT" --file "$RECORDS" ;;
        15) caption 15; run alr ev --project "$PLAN_PROJECT" ;;
        16) caption 16; dashboard ;;
        *) demo_fail "no step $1 (steps are 1 to $LAST)" ;;
    esac
}

if [ "${1:-}" = "--list" ]; then
    i=1
    while [ "$i" -le "$LAST" ]; do
        echo "$i. ${CAPTIONS[$i]}"
        i=$((i + 1))
    done
    exit 0
fi

if [ $# -eq 0 ]; then
    set -- $(seq 1 "$LAST")
fi
for n in "$@"; do
    step "$n"
done
