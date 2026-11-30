"""``alr accept``: accept a task of a project, or withdraw its acceptance (SPEC §9.2).

    alr accept --project P --task T [--grade 1-5] [--evidence E] [--reason R] [--by NAME]
               [--file SINK]
    alr accept --withdraw --project P --task T --reason R [--by NAME] [--file SINK]

The acceptance takes the next ``seq`` of (project, task) in the sink, read
and appended under the sink's lock (``viewer.plan_cli`` says who, where and
the idempotency rule). A task that no plan of the project holds is accepted
with a warning: the spec allows it, and it earns nothing until a plan holds
it. A withdrawal carries no grade and needs a reason; there must be an
acceptance in force to withdraw.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any, TextIO

from alr_emit import plans
from alr_emit.projects import visible
from alr_emit.viewer.cli import Refusal
from alr_emit.viewer.plan_cli import (
    ENV_PRINCIPAL,
    Held,
    UsageError,
    _Lock,
    _principal,
    _project,
    _sink,
    _task,
    _write,
    now,
    read_plan_documents,
    run,
)


def _grade(text: str) -> int:
    """``--grade``: one ASCII digit (``int`` would also read a space, a sign or another
    script's digit)."""
    if len(text) != 1 or text not in "0123456789":
        raise argparse.ArgumentTypeError(f"{visible(text)} is not a grade from 1 to 5")
    return int(text)


def named(task: str, project: str) -> str:
    """A task as accept's lines name it: ``P-1:design``, whose name already says its
    project, as it is; any other task with its project (``design of P-1``)."""
    return task if task.startswith(f"{project}:") else f"{task} of {project}"


def cmd_accept(args: argparse.Namespace, out: TextIO) -> int:
    who = _principal(args, "accepted_by")
    project, task = _project(args.project), _task(args.task)
    if args.withdraw:
        if args.grade is not None:
            raise UsageError("a withdrawal carries no grade; leave --grade out")
        if not (args.reason or "").strip():
            raise UsageError("--withdraw needs --reason: say why the task is no longer accepted")
    sink = _sink(args)
    with _Lock(sink):
        held = Held(read_plan_documents([sink.path]))
        taken = held.taken(plans.ACCEPTANCE_SCHEMA, plans.acceptance_key, (project, task))
        seq = held.next_number(plans.ACCEPTANCE_SCHEMA, plans.acceptance_key, (project, task),
                               "seq")
        try:
            doc = plans.build_acceptance(project=project, task=task, seq=seq,
                                         accepted_at=now(), accepted_by=who,
                                         withdrawn=args.withdraw, grade=args.grade,
                                         evidence=args.evidence, reason=args.reason)
        except plans.PlanError as exc:
            raise Refusal(f"{exc}; nothing was written") from exc
        accepted, last = plans.acceptance_state(held.acceptances, project, task)
        # The same command run again: a no-op only against the greatest seq held,
        # never an earlier one (re-accepting after a withdrawal is a new seq), and
        # never when that seq is invalid or in conflict.
        newest = held.acceptances.get((project, task, taken[-1])) if taken else None
        if newest is not None and newest.doc is not None and plans.same_content(
                plans.acceptance_payload(doc), plans.acceptance_payload(newest.doc)):
            verb = "withdrawn" if args.withdraw else "accepted"
            out.write(f"{named(task, project)} is already {verb} with this content as seq "
                      f"{newest.key[2]} ({visible(newest.where[0])}); nothing was written\n")
            return 0
        if args.withdraw and not accepted:
            state = ("its last acceptance, seq " + str(last.key[2]) + ", is a withdrawal"
                     if last is not None else "it has no acceptance")
            raise Refusal(f"{named(task, project)} is not accepted ({state}); there is nothing "
                          "to withdraw; nothing was written")
        unplanned = task not in held.tasks_of_project(project)
        _write(sink, doc)
    if unplanned:
        out.write(f"warning: no plan of {project} in {visible(sink.path)} holds {task}; it is "
                  "recorded anyway (SPEC section 9.2), and earns nothing until a plan holds "
                  "it\n")
    if args.withdraw:
        out.write(f"withdrew the acceptance of {named(task, project)}: seq {seq}, by "
                  f"{visible(who)}, to {visible(sink.path)}\n")
    else:
        grade = f", grade {args.grade}" if args.grade is not None else ""
        out.write(f"accepted {named(task, project)}: seq {seq}, by {visible(who)}{grade}, to "
                  f"{visible(sink.path)}\n")
    return 0


def add_parser(sub: Any, common: Callable[..., None]) -> None:
    """``alr accept`` on the ``alr`` parser."""
    p = sub.add_parser("accept", help="accept a task of a project, or --withdraw an acceptance")
    p.add_argument("--project", help="the project: the value of its project: tag (default: "
                                      "the project key)")
    p.add_argument("--task", required=True, help="the task: the value of its task: tag")
    p.add_argument("--withdraw", action="store_true",
                   help="withdraw the task's acceptance (needs --reason; no --grade)")
    p.add_argument("--grade", type=_grade, choices=range(1, 6), metavar="1-5",
                   help="the accepting principal's grade of the task")
    p.add_argument("--evidence", help="where the accepted work can be found or checked")
    p.add_argument("--reason", help="why the task is accepted or withdrawn")
    p.add_argument("--by", help=f"who accepts (default: ${ENV_PRINCIPAL}; required)")
    p.add_argument("--file", metavar="FILE",
                   help="the sink to append to (default: the emitters' record file)")
    p.set_defaults(func=run(cmd_accept))
