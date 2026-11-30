# Sourced by ./setup.sh, ./seed_corpus.sh and ./show.sh; never run on its own.
#
# demo_env <demo-dir>: point every location alr reads or writes into the demo
# directory, so nothing the demo does reaches the home you started it from.
#
#   <demo-dir>/home          HOME (Claude Code's settings and commands go here)
#   .config in <demo-dir>/home  XDG_CONFIG_HOME (alr's user config, the profile)
#   <demo-dir>/alr-home      ALR_EMIT_HOME (alr's own state)
#   <demo-dir>/alr-home/records.jsonl   ALR_EMIT_SINK (the record file)
#   <demo-dir>/venv          the demo's own alr install (first on PATH)
#   <demo-dir>/project       the working directory the in-session commands name
#
# Every name the records, tags and grades carry is "demo-dev", never your user name.

DEMO_AGENT=demo-dev
DEMO_MARKER=.alr-demo

demo_fail() {
    echo "demo: $*" >&2
    exit 2
}

# A path made absolute, normalised (".", "..") and with every symbolic link
# resolved, whether or not it exists yet.
demo_resolve() {
    python3 -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

# ---- BEGIN home refusal --------------------------------------------------------
# The only lines in the kit that name the home the scripts were started from or
# the user's own home (tests/test_demo_kit.py checks that). Both are read here,
# resolved, and used only to refuse.

# The caller's home ($HOME as the script was started) and the user's own home
# (the password database's, which no variable can move), each resolved.
demo_homes() {
    DEMO_CALLER_HOME=""
    DEMO_USER_HOME=""
    if [ -n "${HOME:-}" ]; then
        DEMO_CALLER_HOME="$(demo_resolve "$HOME")" || demo_fail "cannot resolve HOME (python3 is required)"
    fi
    DEMO_USER_HOME="$(python3 -I -c 'import os, pwd; print(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))')" \
        || demo_fail "cannot read the user's home (python3 is required)"
}

# demo_refuse_home_or_above <resolved path> <what>: refuse a path that is a home or
# a directory above one. The demo directory: a reset deletes it.
demo_refuse_home_or_above() {
    for demo_home in "$DEMO_CALLER_HOME" "$DEMO_USER_HOME"; do
        [ -n "$demo_home" ] || continue
        case "${demo_home%/}/" in
            "${1%/}"/*) demo_fail "$2 may not be a home, or above one: $1" ;;
        esac
    done
}

# demo_refuse_home_files <resolved path> <what>: refuse a path that is a home, above
# one, or in a home's dot-directory (~/.claude holds your real transcripts,
# ~/.alr-emit your records, and any ~/.<name> is a program's own). A plain
# directory under a home, such as ~/tmp/corpus, is admitted: it is only read.
demo_refuse_home_files() {
    demo_refuse_home_or_above "$1" "$2"
    for demo_home in "$DEMO_CALLER_HOME" "$DEMO_USER_HOME"; do
        [ -n "$demo_home" ] || continue
        case "${1%/}/" in
            "${demo_home%/}"/.*) demo_fail "$2 may not be in a home's dot-directory: $1" ;;
        esac
    done
}
# ---- END home refusal ----------------------------------------------------------

demo_env() {
    [ -n "${1:-}" ] || demo_fail "usage: $(basename "$0") <demo-dir> ..."
    case "$1" in
        /*) ;;
        *) demo_fail "the demo directory must be an absolute path: $1" ;;
    esac
    demo_homes
    DEMO_DIR="$(demo_resolve "$1")" || demo_fail "cannot resolve $1 (python3 is required)"
    [ "$DEMO_DIR" != "/" ] || demo_fail "the demo directory cannot be /"
    demo_refuse_home_or_above "$DEMO_DIR" "the demo directory"

    export HOME="$DEMO_DIR/home"
    export XDG_CONFIG_HOME="$HOME/.config"
    export XDG_STATE_HOME="$HOME/.local/state"
    export XDG_DATA_HOME="$HOME/.local/share"
    export XDG_CACHE_HOME="$HOME/.cache"
    export ALR_EMIT_HOME="$DEMO_DIR/alr-home"
    export ALR_EMIT_SINK="$ALR_EMIT_HOME/records.jsonl"
    export ALR_EMIT_AGENT_ID="$DEMO_AGENT"
    export ALR_TAGGER="$DEMO_AGENT"
    export ALR_GRADER="$DEMO_AGENT"
    # Anything else that would steer alr elsewhere is dropped.
    unset ALR_EMIT_PRICES_DIR ALR_LOG_DIR ALR_PROFILE GROK_HOME HERMES_HOME
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    # pip runs `rustc --version` for its User-Agent whenever a rustc is on PATH,
    # even with --no-index. With HOME moved, a rustup rustc whose selected toolchain
    # is missing may fetch it; rustup 1.28.1 and later honour this and fail instead.
    export RUSTUP_AUTO_INSTALL=0
    export PATH="$DEMO_DIR/venv/bin:$PATH"
    DEMO_PROJECT="$DEMO_DIR/project"
}

# The demo directory must be one ./setup.sh made.
demo_require_setup() {
    [ -f "$DEMO_DIR/$DEMO_MARKER" ] || demo_fail "no demo set up in $DEMO_DIR (run ./setup.sh first)"
    [ -x "$DEMO_DIR/venv/bin/alr" ] || demo_fail "no alr in $DEMO_DIR/venv (run ./setup.sh again)"
}
