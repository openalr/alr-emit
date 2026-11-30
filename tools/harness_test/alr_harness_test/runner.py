"""Runs scenarios against a terminal and collects results."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from . import alr_assert
from .sandbox import RunSandbox, UserConfigGuard, UserConfigRefused
from .scenario import PROMPT_MARKER, Scenario, Step
from .terminal import IdleTimeout, Terminal, TerminalError

POLL_S = 0.2


@dataclass
class ScenarioResult:
    id: str
    title: str
    status: str  # pass | fail | not_run
    reason: str = ""
    screen: str = ""  # path of a saved screen, on failure


def _resolve(marker: str, prompt: str) -> str:
    return prompt if marker == PROMPT_MARKER else marker


def _wait_file(evidence: alr_assert.Evidence, step: Step) -> None:
    a = step.args
    deadline = time.monotonic() + float(a.get("timeout", 10))
    while True:
        try:
            alr_assert.run_check(evidence, a["file"], a["check"], dict(a.get("args", {})))
            return
        except alr_assert.Failed as exc:
            if time.monotonic() >= deadline:
                raise alr_assert.Failed(str(exc)) from None
        time.sleep(POLL_S)


def _check_screen(evidence: alr_assert.Evidence, screen: str, args) -> None:
    if "matches_reply" in args:
        alr_assert.reply_on_screen(evidence, screen, args["matches_reply"])
    elif args["contains"] not in screen:
        raise alr_assert.Failed(f"screen lacks {args['contains']!r}")


def _wait_screen(term: Terminal, evidence: alr_assert.Evidence, step: Step) -> None:
    a = step.args
    deadline = time.monotonic() + float(a.get("timeout", 10))
    while True:
        try:
            _check_screen(evidence, term.screen(), a)
            return
        except alr_assert.Failed as exc:
            if time.monotonic() >= deadline:
                raise alr_assert.Failed(str(exc)) from None
        time.sleep(POLL_S)


def run_step(step: Step, term: Terminal, evidence: alr_assert.Evidence, prompt: str) -> None:
    a = step.args
    if step.kind == "send":
        term.send_literal(a["text"])
        term.send_enter()
    elif step.kind == "paste":
        term.paste(a["text"])
    elif step.kind == "wait":
        term.wait_idle(_resolve(a["marker"], prompt), float(a.get("stable_for", 1.0)),
                       float(a.get("timeout", 30.0)))
    elif step.kind == "expect_file":
        _wait_file(evidence, step)
    elif step.kind == "expect_screen":
        _wait_screen(term, evidence, step)
    else:  # pragma: no cover - validated at load
        raise ValueError(step.kind)


def run_scenario(scenario: Scenario, term: Terminal, box: RunSandbox, prompt: str,
                 out_dir: Path | None = None) -> ScenarioResult:
    if scenario.pending:
        return ScenarioResult(scenario.id, scenario.title, "not_run", "not written yet")
    evidence = alr_assert.Evidence(box)
    for n, step in enumerate(scenario.steps, 1):
        try:
            run_step(step, term, evidence, prompt)
        except alr_assert.Failed as exc:
            return ScenarioResult(scenario.id, scenario.title, "fail", f"step {n}: {exc}",
                                  _save(term, out_dir or box.out, scenario.id))
        except IdleTimeout as exc:
            return ScenarioResult(scenario.id, scenario.title, "fail",
                                  f"step {n}: screen did not settle",
                                  str(exc.screen_path or ""))
        except (TerminalError, ValueError) as exc:
            return ScenarioResult(scenario.id, scenario.title, "fail", f"step {n}: {exc}",
                                  _save(term, out_dir or box.out, scenario.id))
    return ScenarioResult(scenario.id, scenario.title, "pass")


def _save(term: Terminal, out_dir: Path, label: str) -> str:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{label}-failed-screen.txt"
        path.write_text(term.screen() + "\n", encoding="utf-8")
        return str(path)
    except (TerminalError, OSError):
        return ""


def run_all(scenarios: list[Scenario], make_box: Callable[[str], RunSandbox],
            make_terminal: Callable[[RunSandbox], Terminal], prompt: str,
            allow_user_config: bool = False, ready_timeout: float = 60.0) -> list[ScenarioResult]:
    """Each scenario gets a fresh run directory and a fresh terminal, killed
    afterwards whatever happened. A scenario that changes user-level config
    files is refused (nothing started) unless ``allow_user_config``; when it
    runs, those files are saved first and put back afterwards."""
    results = []
    for sc in scenarios:
        if sc.pending:
            results.append(run_scenario(sc, None, None, prompt))  # type: ignore[arg-type]
            continue
        box = make_box(sc.id)
        try:
            guard = UserConfigGuard(sc.touches_user_config, allowed=allow_user_config,
                                    backup_dir=box.out / "user-config-backup")
            with guard:
                results.append(_run_in_terminal(sc, box, make_terminal, prompt, ready_timeout))
        except UserConfigRefused:
            results.append(ScenarioResult(sc.id, sc.title, "fail", "needs --allow-user-config"))
    return results


def _run_in_terminal(sc: Scenario, box: RunSandbox, make_terminal: Callable[[RunSandbox], Terminal],
                     prompt: str, ready_timeout: float) -> ScenarioResult:
    """One scenario in its own terminal. A terminal that cannot start, or
    whose screen cannot be read while waiting for the prompt, fails this
    scenario with the reason; the run goes on with the next."""
    try:
        term = make_terminal(box)
    except (TerminalError, ValueError) as exc:
        return ScenarioResult(sc.id, sc.title, "fail", f"the terminal did not start: {exc}")
    try:
        try:
            term.wait_idle(prompt, stable_for=0.5, timeout=ready_timeout)
        except IdleTimeout as exc:
            result = ScenarioResult(sc.id, sc.title, "fail", "harness never showed its prompt",
                                    str(exc.screen_path or ""))
        except TerminalError as exc:
            result = ScenarioResult(sc.id, sc.title, "fail", f"waiting for the prompt: {exc}")
        else:
            result = run_scenario(sc, term, box, prompt)
    except BaseException:
        with contextlib.suppress(TerminalError):
            term.kill()
        raise
    try:
        term.kill()
    except TerminalError as exc:
        # A server that survived is reported in the results, never hidden.
        said = f"server not stopped: {exc}"
        return ScenarioResult(sc.id, sc.title, "fail", f"{result.reason}; {said}" if result.reason else said,
                              result.screen)
    return result


def to_dicts(results: list[ScenarioResult]) -> list[dict]:
    return [asdict(r) for r in results]
