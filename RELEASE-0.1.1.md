# OpenALR alr-emit 0.1.1 release notes

These notes describe OpenALR alr-emit 0.1.1. It changes text and package metadata only. No behavior
changed: your records, your configuration and every command are exactly as in 0.1.0.

## What changed

- **A short front page.** `README.md` is now a page of about 90 lines: what `alr-emit` does, how to
  install it, a first record with Claude Code, what it works with, and where the documentation is. It is
  the page PyPI shows.
- **The full manual moved to `MANUAL.md`.** The text is the 0.1.0 manual, unchanged except for its title,
  the version number where it appears, and two places that now say "this manual". The pointers to it in the release notes, the walkthrough
  `kit/TRY.md`, the Hermes plugin README and the configuration message `alr check` prints now name the
  manual. The Claude Code command files still say README; they change in the next release.
- **Package metadata.** The PyPI summary reads "An open record of what agent work costs", with more
  keywords and classifiers. The project links gain Source, Issues and Specification beside Documentation.
  The package version is 0.1.1, and the wheel is `alr_emit-0.1.1-py3-none-any.whl`.
- **One help line.** `alr projects check --help` said the project list `alr-projects.csv` is found "in
  the state directory". It is found in the OpenALR home (`ALR_EMIT_HOME`, else `~/.alr-emit`), and the
  help now says so.

## Upgrading

Install over 0.1.0 with `uv tool install --reinstall alr-emit`. Your records and your configuration are
read exactly as before.

## Known limits

The manual's "Known limitations" section lists them, per harness. They are the same as in 0.1.0.
