# alr-emit maintainer tools

These tools are for working on alr-emit itself. None of them is in the
wheel. The package README (the PyPI page) describes the package.

## Live harness test (development tool)

`tools/harness_test/` (package `alr_harness_test`) drives a real coding-agent
terminal UI inside a private tmux server and checks what OpenALR wrote. It is a
development tool: it is not in the wheel, the default `pytest tests` run does
not collect it, and nothing in `alr_emit` imports it. It runs on macOS and
Linux only.

```
make live-harness-test HARNESS=claude-code        # or grok, hermes
python -m alr_harness_test run --live --harness claude-code   # with PYTHONPATH=tools/harness_test
python -m alr_harness_test run --dry-run --harness claude-code
python -m alr_harness_test table result.json ...
```

`run` refuses unless it is given `--live` (start the real harness; it spends
real model turns) or `--dry-run` (print the plan and the exact tmux calls it
would make, and start nothing: no probe, no directory, no process).

**Before the first live run.** Install the kit into the harness yourself
(`alr install <harness>`); the tool does not. Have tmux installed and the
harness logged in as the user who runs the tool. Real tmux is used only when
you opt in: set `ALR_HARNESS_REAL_TMUX=1` for a live run, and only on a host
where tmux can show a screen (on some hosts reading a screen with
`capture-pane` brings the tmux server down). Without it, `run --live` refuses
before it starts anything. With it, the tool first checks tmux with
`tmux -V` and `has-session` on a throwaway private server, never reading a
screen. The prompt marker (text that
is on screen when the harness waits for input) is a guess per harness; if the
first run times out waiting for it, pass `--marker TEXT`. Use `--machine NAME`
to name the machine in the results row.

**What a run does.** For each scenario it makes a fresh run directory, starts
the harness in a fresh private tmux server (the socket is a file inside the
run directory, never the default server and never the shared socket
directory), types the scenario's commands, and asserts on the files OpenALR wrote:
`records.jsonl`, the session's `changes.jsonl`, and `replies.jsonl`. The screen
is only a cross-check that what the person sees equals the journaled reply.
Text and Enter are always separate sends; a literal newline in a send is
refused (a multi-line prompt is a bracketed paste). When a file is the
evidence, the scenario waits on the file, not the screen. The server is killed
afterwards and its socket file must be gone; a server that survives its kill
keeps its socket file and fails the scenario with the reason. A terminal that
fails to start, or whose screen cannot be read while waiting for the prompt,
fails that scenario only: the others still run and the result file is written. The scenarios are data in
`alr_harness_test/scenarios.py`: the tag command's replies, the control
command, the turns command, and resend safety, for Claude Code; Grok Build and
Hermes have named stubs that report `n/a`.

**What it touches.** Everything OpenALR writes goes to the run directory, because
every run sets `ALR_EMIT_HOME`, `ALR_EMIT_SINK`, `XDG_CONFIG_HOME`, and
`XDG_STATE_HOME` there and drops any `ALR_*` variable inherited from your
shell. The harness itself runs as you, with your environment and your
existing login, so it can still reach its own model service. The only other
side effect is the harness's own session data, which the harness writes.

**What it never touches.** It never reads, copies, or writes a harness's
credential or configuration files, and it never installs the kit. A step that
would change a harness's user-level configuration is refused unless you pass
`--allow-user-config`; then the tool saves a byte copy of exactly the files
that step changes (in the run's `out/user-config-backup/`, with a manifest),
and puts them back in a `finally` block, including a file that did not exist
(it is removed again). Files named like credentials are refused even then. No
scenario needs this today.

**Results.** `run` writes `<runs dir>/<stamp>-<harness>-result.json`, with the
harness version from `<binary> --version` in its header, and prints the
markdown table: one row per machine and harness, one column per scenario,
`pass` or the failing assertion's short reason, then Notes.

```
| Machine | Harness (version) | tag-command-replies | control-command | turns-command | resend-safety | Notes |
|---|---|---|---|---|---|---|
| linux-host | Claude Code (2.1.999) | pass | pass | pass | pass |  |
```

**Tests of the tool itself** are offline, use a fake terminal program in a
temporary directory that answers OpenALR's commands with OpenALR's own command code
(so the scenarios are checked against OpenALR's real wording), never start a real harness, and run
with an explicit path: `uv run --extra dev python -m pytest tools/harness_test/tests -q`.
Those that need real tmux run only with `ALR_HARNESS_REAL_TMUX=1` set; otherwise
they skip, with the reason, whether or not tmux is installed. With it set,
they still skip where tmux is missing or does not answer.

## Reference pages for the docs site (development tool)

`tools/gen_docs_reference.py` writes the documentation site's four reference
pages (`cli.md`, `slash-commands.md`, `config-keys.md`, and `environment.md`)
from the code: the `alr` argument parser, the installed slash commands and the
forms the help screen lists, the configuration defaults and their scope tables,
and the environment-variable names. Nobody edits those pages by hand.
`python tools/gen_docs_reference.py --out DIR` writes them, and
`python tools/gen_docs_reference.py --check DIR` exits 1 and names each page in
`DIR` that differs from fresh output, and each file in `DIR` it would not write
(a retired page): the site's CI runs it against the pinned
alr-emit version, so a page that no longer matches the code fails the build.
`tests/test_gen_docs_reference.py` checks the generator itself.

## Checking a release

Three GitHub Actions workflows check the package and publish it. None uses a
secret.

- **`ci`** (`.github/workflows/ci.yml`) runs on every push and pull request.
  Its `dists` job builds the sdist and the wheel from the commit and runs
  `tools/check_dists.py` on both: their metadata must parse with validation, the
  long description must render, the sdist must hold every file the wheel ships
  (the package, `spec/`, and the plugins), and neither may hold anything the
  export leaves out. It then runs `twine check --strict` on both. Its
  `dists-install` job installs the wheel from a local file index into a fresh
  virtual environment on Windows, macOS, and Linux, runs `alr --version`, and
  writes and reads back one record from a shipped test transcript
  (`tools/check_installed.py`). The same checks run by hand:

  ```
  uv build --out-dir dist
  uv run --no-project --with "packaging==26.3" --with "markdown-it-py==4.2.0" --with "mdurl==0.1.2" python tools/check_dists.py dist .
  uvx --from "twine==7.0.0" twine check --strict dist/*
  ```

  and, from a venv holding the wheel, `python tools/check_installed.py <version> fixtures`.
- **`publish-testpypi`** (`.github/workflows/publish-testpypi.yml`) is the dry
  run, started only by hand from the Actions tab. It builds and checks the
  distributions, uploads them to TestPyPI through trusted publishing (a
  short-lived identity GitHub issues to the publish job; no token is stored),
  and installs the uploaded version back from TestPyPI to run `alr --version`.
  It needs a pending trusted publisher registered on TestPyPI for this
  repository, this workflow file, and the environment `testpypi`. TestPyPI takes
  each version once.
- **`publish-pypi`** (`.github/workflows/publish-pypi.yml`) publishes a release,
  started only by hand from the Actions tab with the release tag. It refuses a
  tag that is not `v<major>.<minor>.<patch>` or `v<major>.<minor>.<patch>rc<N>`,
  a checkout that is not the commit the tag names, and a tag
  whose version is not the package's. It builds and checks the distributions as
  the dry run does, publishes them through trusted publishing with the
  environment `pypi`, and installs the published version back from PyPI to run
  `alr --version`. PyPI takes each version once. The maintainer's one-time
  setup is a trusted publisher on PyPI for this repository, the workflow file
  `publish-pypi.yml`, and the environment `pypi`, and that environment in the
  repository's settings.
