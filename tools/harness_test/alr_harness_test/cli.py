"""Command line: ``python -m alr_harness_test run|table``.

``run`` refuses unless ``--live`` (start the real harness) or ``--dry-run``
(print the plan and the exact commands, start nothing) is given.
"""

from __future__ import annotations

import argparse
import os
import platform
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TextIO

from . import results as rs
from .harness import PROFILES, ProbeError, probe_version, start_command, which
from .runner import ScenarioResult, run_all, to_dicts
from .sandbox import RunSandbox, SandboxError, UserConfigRefused
from .scenario import PROMPT_MARKER, Scenario, Step, describe_step
from .scenarios import HARNESS_NAMES, scenarios_for
from .terminal import Terminal, TmuxPlan, TmuxTerminal, real_tmux_allowed, tmux_usable

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2


def session_env(env: Mapping[str, str]) -> dict[str, str]:
    """The variables put on the harness's own command line (alr's and XDG's)."""
    return {k: env[k] for k in env if k.startswith(("ALR_", "XDG_"))}


def _plan_step(step: Step, plan: TmuxPlan) -> tuple[list[list[str]], str]:
    """The tmux calls one step makes, through the same terminal methods the
    runner calls, and a note on how often they run."""
    a = step.args
    if step.kind == "send":
        plan.send_literal(a["text"])
        plan.send_enter()
        return plan.take(), ""
    if step.kind == "paste":
        plan.paste(a["text"])
        return plan.take(), ""
    if step.kind == "wait":
        plan.screen()
        return plan.take(), "repeated until the screen is idle"
    if step.kind == "expect_screen":
        plan.screen()
        return plan.take(), f"repeated until it holds, up to {a.get('timeout', 10)}s"
    return [], f"no tmux call: reads {a['file']} under the run directory, up to {a.get('timeout', 10)}s"


def _argv_lines(calls: Sequence[Sequence[str]], note: str, indent: str) -> list[str]:
    lines = [f"{indent}$ {shlex.join(argv)}" for argv in calls]
    if note:
        lines.append(f"{indent}  ({note})")
    return lines


def plan_lines(scenarios: Sequence[Scenario], harness: str, marker: str, *, env: Mapping[str, str] | None = None,
               tmux: str = "tmux", run: str = "<run dir>", session: str = "<session>") -> list[str]:
    """The dry run's plan. Every line starting with ``$`` is the full argv of
    a tmux call, as ``TmuxTerminal`` makes it on a live run, in order."""
    profile = PROFILES[harness]
    box = RunSandbox(Path(run))
    plan = TmuxPlan(start_command(profile), socket_path=box.socket_path(), cwd=box.work, tmux=tmux,
                    env=session_env(box.env({} if env is None else env)), session=session)
    lines = [
        f"harness: {harness}",
        f"version probe: {shlex.join([profile.binary, *profile.version_args])}   (live only)",
        f"prompt marker: {marker!r}",
        "each scenario gets a fresh run directory and a fresh private tmux server, started with:",
        *_argv_lines(plan.take(), "", "  "),
        "  (the harness runs as the invoking user, with that user's existing login and environment)",
        "then it waits for the prompt marker:",
    ]
    plan.screen()
    lines += _argv_lines(plan.take(), "repeated until the screen is idle", "  ")
    lines.append("")
    for sc in scenarios:
        lines.append(f"scenario {sc.id}: {sc.title}")
        if sc.pending:
            lines.append("  (not written yet: reported as n/a)")
        for n, step in enumerate(sc.steps, 1):
            shown = describe_step(step).replace(PROMPT_MARKER, marker)
            lines.append(f"  {n}. {step.kind}: {shown}")
            lines += _argv_lines(*_plan_step(step, plan), "       ")
        lines.append("")
    plan.kill()
    lines.append("then the server is killed and its socket file must be gone:")
    lines += _argv_lines(plan.take(), "", "  ")
    return lines


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="alr_harness_test", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the scenarios for one harness")
    r.add_argument("--harness", required=True, choices=HARNESS_NAMES)
    r.add_argument("--live", action="store_true", help="start the real harness (spends real model turns)")
    r.add_argument("--dry-run", action="store_true", help="print the plan and the exact commands; start nothing")
    r.add_argument("--scenario", action="append", default=[], metavar="ID", help="only these scenarios")
    r.add_argument("--runs-dir", type=Path, help="where run directories go (default: a temp directory)")
    r.add_argument("--machine", default=None, help="machine name for the results row (default: this host's)")
    r.add_argument("--marker", default=None, help="text that shows the harness is ready for input")
    r.add_argument("--tmux", default="tmux", help="the tmux executable")
    r.add_argument("--ready-timeout", type=float, default=60.0,
                   help="seconds to wait for the harness's first prompt (default 60)")
    r.add_argument("--allow-user-config", action="store_true",
                   help="permit a step to change user-level harness config (saved and restored)")
    t = sub.add_parser("table", help="make the markdown results table from result files")
    t.add_argument("results", nargs="+", type=Path)
    return p


TerminalFactory = Callable[[RunSandbox, Mapping[str, str], Sequence[str], str], Terminal]


def _tmux_factory(tmux: str) -> TerminalFactory:
    def make(box: RunSandbox, env: Mapping[str, str], command: Sequence[str], marker: str) -> Terminal:
        return TmuxTerminal(command, socket_path=box.socket_path(), cwd=box.work, tmux=tmux, out_dir=box.out,
                            env=session_env(env), popen_env=env)
    return make


def _run(args: argparse.Namespace, out: TextIO, err: TextIO, env: Mapping[str, str],
         factory: TerminalFactory | None) -> int:
    profile = PROFILES[args.harness]
    marker = args.marker or profile.marker
    scenarios = scenarios_for(args.harness)
    if args.scenario:
        unknown = set(args.scenario) - {s.id for s in scenarios}
        if unknown:
            print(f"unknown scenario: {', '.join(sorted(unknown))}", file=err)
            return EXIT_USAGE
        scenarios = [s for s in scenarios if s.id in args.scenario]
    if args.dry_run:
        print("\n".join(plan_lines(scenarios, args.harness, marker, env=env, tmux=args.tmux)), file=out)
        return EXIT_OK
    if not args.live:
        print("refusing: this starts a real harness and spends real turns. Pass --live to do that, "
              "or --dry-run to see the plan.", file=err)
        return EXIT_USAGE
    if sys.platform.startswith("win"):
        print("the Windows backend is not implemented yet; only tmux (macOS, Linux) works", file=err)
        return EXIT_USAGE
    needs_config = [s.id for s in scenarios if s.touches_user_config]
    if needs_config and not args.allow_user_config:
        print(f"refusing: {', '.join(needs_config)} would change user-level harness config; "
              "pass --allow-user-config to permit it", file=err)
        return EXIT_USAGE
    if factory is None:
        allowed, why = real_tmux_allowed(env)
        if not allowed:
            print(why, file=err)
            return EXIT_USAGE
    try:
        version = probe_version(profile, env)
    except ProbeError as exc:
        print(f"version probe failed: {exc}", file=err)
        return EXIT_USAGE
    runs = (args.runs_dir or Path(tempfile.gettempdir()) / "alr-harness-test").resolve()
    runs.mkdir(parents=True, exist_ok=True)
    if factory is None:
        ok, why = tmux_usable(runs / f"probe-{os.getpid()}.sock", args.tmux, env)
        if not ok:
            print(why, file=err)
            return EXIT_USAGE
        factory = _tmux_factory(args.tmux)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    boxes: list[RunSandbox] = []

    def make_box(name: str) -> RunSandbox:
        box = RunSandbox.create(runs, run_id=f"{stamp}-{args.harness}-{name}")
        boxes.append(box)
        return box

    def make_terminal(box: RunSandbox) -> Terminal:
        return factory(box, box.env(env), start_command(profile), marker)

    results = run_all(scenarios, make_box, make_terminal, marker, allow_user_config=args.allow_user_config,
                      ready_timeout=args.ready_timeout)
    header = {"machine": args.machine or platform.node() or "linux-host", "harness": args.harness,
              "version": version, "started": stamp}
    result = rs.build_result(header, to_dicts(results))
    target = runs / f"{stamp}-{args.harness}-result.json"
    rs.write_result(target, result)
    print(rs.render_table([result]), file=out)
    print(f"result: {target}", file=out)
    return EXIT_FAIL if any(r.status == "fail" for r in results) else EXIT_OK


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None, err: TextIO | None = None,
         env: Mapping[str, str] | None = None, factory: TerminalFactory | None = None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    env = os.environ if env is None else env
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.cmd == "table":
        try:
            print(rs.render_table(rs.load_results(args.results)), end="", file=out)
        except (OSError, ValueError) as exc:
            print(f"cannot make the table: {exc}", file=err)
            return EXIT_USAGE
        return EXIT_OK
    try:
        return _run(args, out, err, env, factory)
    except (SandboxError, UserConfigRefused, NotImplementedError, ValueError) as exc:
        print(f"refused: {exc}", file=err)
        return EXIT_USAGE


__all__ = ["ScenarioResult", "main", "plan_lines", "which"]
