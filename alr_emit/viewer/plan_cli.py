"""``alr plan``: write and show plans (SPEC §9.1), and the rules ``alr accept`` shares.

    alr plan new    --project P --basis metered|api-equivalent
                    --from FILE.json|FILE.csv|FILE.toml|FILE.xlsx
                    [--by NAME] [--reason R] [--file SINK]
    alr plan revise --project P --basis B --from FILE --reason R [--by NAME] [--file SINK]
    alr plan show   --project P [--basis B] [--json] [FILES...]
    alr plan template [--format json|toml|csv]
    alr plan lists [--project P] [--json]
    alr plan workbook [--out FILE]
    alr plan [--by NAME] [--file SINK]      (no subcommand, on a terminal: the interview)

The plan file is JSON, CSV or a workbook (.xlsx, ``alr_emit.plan_workbook``) on every
Python, or TOML on Python 3.11+ (``alr_emit.plans``).

The rules below hold for ``alr accept`` too (``viewer.accept_cli``).

Who: ``issued_by`` / ``accepted_by`` is ``--by``, else ``$ALR_PRINCIPAL``,
else the command exits 2. It is never taken from the OS user, the host name
or a credential. A principal holding ``<`` or ``>`` (a stand-in such as
``<your id>`` pasted as it is) is refused, exit 2, and nothing is written.

Where: a document is appended to the sink the records go to (``--file``,
else ``$ALR_EMIT_SINK``, else the configured record file), as one JSON line,
under the sink's lock, after it is validated; an invalid document is never
written. The lock is held across reading the sink and appending, so two
writers take turns: the second one reads what the first wrote, then takes
the next version (or seq), says the document is already there, or refuses.

Idempotency: a command whose document would be identical in content to the
LATEST document of its key space (the newest plan version of the project and
basis, or the greatest seq of the task; when it was issued, and its version
or seq, left out) writes nothing and says so. The same content as an earlier
document is never a no-op: re-accepting after a withdrawal takes the next
seq, and going back to an earlier plan takes the next version. A different
document is never written under a key the sink already holds.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, TextIO

from alr_emit import plan_workbook, plans
from alr_emit.display import exception_detail, refusal_text
from alr_emit.projects import visible
from alr_emit.sink import JsonlSink, SinkLockTimeout, resolve_sink_path
from alr_emit.viewer import corpus
from alr_emit.viewer.cli import Refusal

# Who issues a plan or accepts a task, when --by does not say.
ENV_PRINCIPAL = "ALR_PRINCIPAL"
LOCK_TIMEOUT_S = 10
SHOW_VERSION = 2          # 2: versions_missing holds [first, last] intervals, not numbers
# The greatest version or seq a writer may take: the reader takes no integer literal
# of more digits, so one more could never be read back (``Held.next_number``).
MAX_NUMBER = 10 ** plans.MAX_INT_DIGITS - 1

TOML_TEMPLATE = """\
# An alr plan file in TOML (SPEC section 9.1); TOML needs Python 3.11 or later,
# JSON works on every Python (alr plan template --format json). Use it with:
#   alr plan new --project PROJECT --basis metered --from plan.toml --by NAME
#   alr plan revise --project PROJECT --basis metered --from plan.toml --reason WHY
# The project, the cost basis, the version, who issues it and when come from
# the command line, never from this file.
#
# Money: write budget_usd, hours and rate_usd as a string ("1234.50") or an
# integer (8). A TOML float (1234.5) is refused: it is binary, and may not be
# the decimal you wrote. budget_usd takes at most two decimal places.

[[tasks]]
task = "PROJECT:design"           # the value of the task: tag
budget_usd = "6.00"
planned_start = "2026-10-23"      # a full-date, or a date-time with an offset;
planned_finish = "2026-10-24"     # both or neither
baseline_method = "estimate"      # estimate | historical | quote | measured
baseline_note = "where the hours and rates come from"
client = "CLIENT"                 # optional, each a tag value: the planned client,
cost_center = "COST_CENTER"       # cost center and type of work; without client or
work_type = "plan"                # cost_center the project list's apply when reported
# change = "re_estimate"          # on a re-plan only: scope | re_estimate | basis | schedule

[[tasks.human_baseline]]          # one table per role
role = "senior engineer"
hours = 8
rate_usd = "150"

[[tasks]]
task = "PROJECT:orchestration"
budget_usd = "2"
human_baseline = []               # stated: no human effort of its own
baseline_method = "estimate"
baseline_note = "the people's hours are counted in the design task"
work_type = "build"

# On a re-plan, each task of the previous version this file no longer holds:
# [[dropped_tasks]]
# task = "PROJECT:docs"
# change = "scope"                # scope | re_estimate | basis (never schedule)
"""

# The same plan as JSON, which every Python reads. JSON holds no comments: on a
# re-plan a task carries "change", and "dropped_tasks" lists [{"task", "change"}].
JSON_TEMPLATE = """\
{
  "tasks": [
    {
      "task": "PROJECT:design",
      "budget_usd": "6.00",
      "planned_start": "2026-10-23",
      "planned_finish": "2026-10-24",
      "human_baseline": [
        {"role": "senior engineer", "hours": 8, "rate_usd": "150"}
      ],
      "baseline_method": "estimate",
      "baseline_note": "where the hours and rates come from",
      "client": "CLIENT",
      "cost_center": "COST_CENTER",
      "work_type": "plan"
    },
    {
      "task": "PROJECT:orchestration",
      "budget_usd": "2",
      "human_baseline": [],
      "baseline_method": "estimate",
      "baseline_note": "the people's hours are counted in the design task",
      "work_type": "build"
    }
  ]
}
"""
# The same plan as CSV, for people who start from a spreadsheet: one row per task and
# baseline role, a task's own cells on its first row (plans.read_plan_csv). On a re-plan
# a task's change goes in its change column, and a dropped task is a row of its own
# with dropped true and its change; version 1 leaves both blank. The project column
# may name the plan's project on any row (it must equal --project, or stands in for
# it), and client, cost_center and work_type are the task's planned tags (optional).
# The kit ships it as kit/plan-template.csv.
CSV_TEMPLATE = (",".join(plans.CSV_COLUMNS) + "\n"
                "PROJECT,PROJECT:design,6.00,2026-10-23,2026-10-24,estimate,"
                "where the hours and rates come from,,CLIENT,COST_CENTER,plan,"
                "senior engineer,8,150,\n"
                "PROJECT,PROJECT:orchestration,2,,,estimate,"
                "the people's hours are counted in the design task,,,,build,,,,\n")
TEMPLATES = {"json": JSON_TEMPLATE, "toml": TOML_TEMPLATE, "csv": CSV_TEMPLATE}


def now() -> str:
    """The current instant in UTC, as written in ``issued_at`` / ``accepted_at``."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class UsageError(Exception):
    """A command that cannot run as given; printed, exit status 2."""


def _principal(args: argparse.Namespace, field: str) -> str:
    raw = args.by if args.by is not None else os.environ.get(ENV_PRINCIPAL)
    if not raw:
        raise UsageError(f"say who: --by NAME or ${ENV_PRINCIPAL} (the {field}); it is never "
                         "taken from the OS user, the host name or a credential")
    try:
        who = plans.principal(raw, field)
    except plans.PlanError as exc:
        raise UsageError(str(exc)) from exc
    if "<" in who or ">" in who:
        # A stand-in such as <your id> pasted as it is: never a name to issue a record under.
        raise UsageError(f"refused (principal_placeholder): {field}: {plans.short(who)} holds "
                         "< or >, the mark of a placeholder; give your own name with --by NAME "
                         f"or ${ENV_PRINCIPAL}; nothing changed")
    return who


def _here_config():
    """The configuration as seen from the working directory, or None when it
    cannot be read (a default then simply does not apply)."""
    from alr_emit.config import ConfigError, load_config

    try:
        cwd: str | None = os.getcwd()
    except OSError:
        cwd = None
    try:
        return load_config(cwd)
    except (ConfigError, OSError):
        return None


def configured_project() -> str | None:
    """The ``project`` key's value, the default ``--project``; None when unset."""
    cfg = _here_config()
    return (cfg.values.get("project") or None) if cfg is not None else None


def configured_plan_file() -> Path | None:
    """The ``plan_file`` key's file under the repository root (never outside
    it), the default ``--from`` and the interview's offered file; else None."""
    cfg = _here_config()
    return cfg.plan_file_path() if cfg is not None else None


def _project(value: str | None) -> str:
    if value is None:
        value = configured_project()
        if value is None:
            raise UsageError("--project is required (or set project in your config or the "
                             "project config)")
    try:
        return plans.check_project(value, "--project")
    except plans.PlanError as exc:
        raise UsageError(str(exc)) from exc


# The plan file forms that may name their project in a column (plans.CSV_COLUMNS).
PROJECT_COLUMN_FORMS = ("csv", "xlsx")


def _explicit_project(value: str | None, from_file: str) -> str | None:
    """``--project`` checked, or None when it is not given. Without it, a file whose form
    has no project column needs the configured project, refused here before the file is
    read (a usage error, exit 2), as before."""
    if value is not None:
        return _project(value)
    try:
        form = plans.plan_file_form(from_file)
    except plans.PlanInputUnsupported:
        form = ""
    if form not in PROJECT_COLUMN_FORMS:
        _project(None)
    return None


def _plan_project(explicit: str | None, named: str | None) -> str:
    """The plan's project: ``--project``; else the file's project column (which a
    project cell different from --project has already refused); else the configured
    project, as before."""
    if explicit is not None:
        return explicit
    if named is not None:
        return named
    return _project(None)


def _from_file(value: str | None) -> str:
    if value is not None:
        return value
    path = configured_plan_file()
    if path is None:
        raise UsageError("--from is required (or set plan_file in the project config)")
    return str(path)


def _task(value: str) -> str:
    try:
        return plans.check_task(value, "--task")
    except plans.PlanError as exc:
        raise UsageError(str(exc)) from exc


# ------------------------------------------------------------------ reading documents

def read_plan_documents(paths: list[Path], *,
                        refuse_unreadable: bool = True) -> list[tuple[str, dict[str, Any]]]:
    """Every plan and acceptance document in the files, with its ``file:line``.

    The lines are read by the viewer's own reader (``corpus.sink_lines``, each
    line parsed by ``corpus.parse_line``) and told apart by their parsed
    ``alr_schema`` (``plans.schema_of``), never by their raw text, so a line the
    viewer counts as a plan is one here too, with the same numbers: every
    figure and every version or seq is read exactly. Lines of other schemas, and JSON
    values that are not objects, are left to the record reader (``alr check``).

    A line the reader refuses that might be a plan or an acceptance
    (``corpus.UNREADABLE``: not valid UTF-8, not JSON, nested too deeply, a
    number that is not finite, a repeated key, text that is not valid
    Unicode) makes a writer, which must
    prove a key is free, refuse (``refuse_unreadable``, the default); ``plan
    show`` reads past it, as the viewer does.
    """
    out: list[tuple[str, dict[str, Any]]] = []
    for path in paths:
        try:
            for number, doc, why in corpus.sink_lines(path):
                if why in corpus.UNREADABLE and refuse_unreadable:
                    raise Refusal(f"{visible(path)}:{number}: {why}: it may hold a plan or an "
                                  "acceptance, so the key cannot be proved free (alr check "
                                  "lists it); nothing was written")
                if plans.schema_of(doc) is not None:
                    out.append((f"{path}:{number}", doc))
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Refusal(f"cannot read {visible(path)}: {exc.strerror or exception_detail(exc)}") from exc
    return out


class Held:
    """What a set of files holds for plans and acceptances."""

    def __init__(self, docs: list[tuple[str, dict[str, Any]]]) -> None:
        self.docs = docs
        checked = [(w, d, plans.validate(d)) for w, d in docs]
        valid = [(w, d) for w, d, (ok, _) in checked if ok]
        self.invalid = [(w, d, why) for w, d, (ok, why) in checked if not ok]
        self.plans = plans.index([(w, d) for w, d in valid
                                  if d["alr_schema"] == plans.PLAN_SCHEMA], plans.plan_key)
        self.acceptances = plans.index([(w, d) for w, d in valid
                                        if d["alr_schema"] == plans.ACCEPTANCE_SCHEMA],
                                       plans.acceptance_key)

    def taken(self, schema: str, keyer: Callable, head: tuple[str, str]) -> list[int]:
        """Every number used under (head, n) by any document of ``schema``, valid or not."""
        numbers = set()
        for _, doc in self.docs:
            if doc.get("alr_schema") != schema:
                continue
            key = keyer(doc)
            if key is not None and key[:2] == head:
                numbers.add(key[2])
        return sorted(numbers)

    def next_number(self, schema: str, keyer: Callable, head: tuple[str, str],
                    noun: str) -> int:
        """The number after the greatest one held under (head, n), valid or not.

        Refused, naming the line that holds it, when that number is below 1 (a
        foreign line; a writer's next number would follow no valid one) or when
        the next number would leave what the reader reads back as an integer
        (``plans.MAX_INT_DIGITS`` digits): never a traceback, never an unnamed
        refusal from the builder.
        """
        taken = self.taken(schema, keyer, head)
        if not taken:
            return 1
        last = taken[-1]
        if 1 <= last < MAX_NUMBER:
            return last + 1
        where = next(w for w, d in self.docs if d.get("alr_schema") == schema
                     and keyer(d) == (*head, last))
        if last < 1:
            why = f"{noun} {plans.short(last)}, which is below 1 (alr check lists it)"
        else:
            why = (f"a {noun} of {plans.MAX_INT_DIGITS} nines, the greatest a reader reads "
                   "back as an integer")
        raise Refusal(f"{visible(where)} holds {why}, so the next {noun} cannot be "
                      "chosen; nothing was written")

    def tasks_of_project(self, project: str) -> set[str]:
        return {t["task"] for key, held in self.plans.items() if key[0] == project
                for doc in held.docs for t in doc["tasks"]}


def _sink(args: argparse.Namespace) -> JsonlSink:
    return JsonlSink(args.file)


class _Lock:
    """``sink.locked`` as a context that turns a timeout into a refusal."""

    def __init__(self, sink: JsonlSink) -> None:
        self.cm = sink.locked(timeout=LOCK_TIMEOUT_S)

    def __enter__(self) -> None:
        try:
            self.cm.__enter__()
        except SinkLockTimeout as exc:
            raise Refusal(f"{exc}; nothing was written") from exc

    def __exit__(self, *exc: object) -> Any:
        return self.cm.__exit__(*exc)


def _read_plan_file(path: str, project: str | None = None
                    ) -> tuple[dict[str, Any], dict[str, int], str | None]:
    """The plan file named by ``--from``: JSON or CSV anywhere, TOML only with tomllib
    (exit 2 else). A CSV file that cannot be read is a usage error too (exit 2), named by
    its line and column (``plans.read_plan_csv``); its ``project`` column is checked
    against ``project`` (--project) and returned (None when no cell names one)."""
    try:
        form = plans.plan_file_form(path)    # before the file is read: a usage error, exit 2
    except plans.PlanInputUnsupported as exc:
        raise UsageError(f"--from {visible(path)}: {exc}") from exc
    try:
        if form == "xlsx" and Path(path).stat().st_size > plan_workbook.MAX_WORKBOOK_BYTES:
            raise UsageError(f"{visible(path)}: the workbook is larger than "
                             f"{plan_workbook.MAX_WORKBOOK_BYTES} bytes; it is not read; "
                             "nothing was written")
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise Refusal(f"cannot read {visible(path)}: {exc.strerror or exception_detail(exc)}; "
                      "nothing was written") from exc
    if form == "xlsx":
        # A workbook's Plan tab, read as a CSV plan is, every refusal naming its row and
        # column: a usage error (exit 2), as for a CSV file.
        try:
            read = plan_workbook.read_plan(raw, project)
        except plans.PlanError as exc:
            # a row's refusal (CsvPlanError) names the tab; any other is the workbook's
            where = (f" {plan_workbook.PLAN_TAB} tab " if isinstance(exc, plans.CsvPlanError)
                     else ": ")
            raise UsageError(f"{visible(path)}{where}{exc}; nothing was written") from exc
        return read.data, read.first_line, read.project
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        if form == "csv":
            line = raw[:exc.start].count(b"\n") + 1
            raise UsageError(f"{visible(path)} line {line}: not valid UTF-8 (byte {exc.start}); "
                             "save the sheet as CSV UTF-8; nothing was written") from exc
        raise Refusal(f"{visible(path)} is not valid UTF-8 (byte {exc.start}); "
                      "nothing was written") from exc
    if form == "csv":
        try:
            read = plans.read_plan_csv(text, project)
        except plans.PlanError as exc:
            raise UsageError(f"{visible(path)} {exc}; nothing was written") from exc
        return read.data, read.first_line, read.project
    try:
        return plans.read_plan_file(text, path), {}, None
    except plans.PlanError as exc:
        raise Refusal(f"{visible(path)}: {exc}; nothing was written") from exc


def list_files(args: argparse.Namespace) -> dict[str, Any]:
    """The client and cost-center list files (``tag_lists``) named by ``--clients`` and
    ``--cost-centers``, else their variables, else the state directory; a named file
    that cannot be found is a usage error (exit 2)."""
    from alr_emit import tag_lists
    from alr_emit.projects import ProjectsError

    out: dict[str, Any] = {}
    for key, attr in (("client", "clients"), ("cost_center", "cost_centers")):
        try:
            out[key] = tag_lists.open_list(key, getattr(args, attr, None))
        except ProjectsError as exc:
            raise UsageError(refusal_text(exc)) from exc
    return out


def check_task_tags(data: dict[str, Any], lists: dict[str, Any], out_err: TextIO) -> None:
    """``tag_checks`` over a plan file's tasks: a client, cost_center or work_type on none
    of its key's valid values (``tag_lists.valid_values``) is warned of on stderr, or,
    where the config sets ``tag_checks = "refuse"``, refused before anything is written.
    The words name the task and the key, never the value. A looked-up default is never
    checked: only what the file gave."""
    from alr_emit import tag_lists
    from alr_emit.config import TAG_CHECKS_REFUSE

    cfg = _here_config()
    values = cfg.values if cfg is not None else {}
    refuse = values.get("tag_checks") == TAG_CHECKS_REFUSE
    valid = {key: tag_lists.valid_values(key, values, lists) for key in tag_lists.CHECKED_KEYS}
    # A list file that exists but holds a problem fails closed for its key: refused, or
    # warned of, once, naming the file, when a task gives that key.
    given = {key for task in data.get("tasks") or [] if isinstance(task, dict)
             for key in tag_lists.CHECKED_KEYS if isinstance(task.get(key), str)}
    broken = set()
    for key in tag_lists.LIST_FILES:
        trouble = tag_lists.list_trouble(key, lists.get(key)) if key in given else None
        if trouble is None:
            continue
        broken.add(key)
        if refuse:
            raise Refusal(f"refused ({key}_list_problem): "
                          f"{tag_lists.trouble_words(key, trouble)}; nothing was written")
        out_err.write(f"alr: warning: {tag_lists.trouble_words(key, trouble)}; accepted\n")
    for task in data.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        for key in tag_lists.CHECKED_KEYS:
            value = task.get(key)
            if key in broken or not isinstance(value, str) or \
                    not tag_lists.unlisted(key, value, valid[key]):
                continue
            where = f"task {plans.short(task.get('task'))}" if not isinstance(
                task.get("task"), str) else f"task {visible(task['task'])}"
            words = tag_lists.unlisted_words(key, lists.get(key))
            if refuse:
                raise Refusal(f"refused ({key}_unlisted): {where}: {words}; nothing was "
                              "written")
            out_err.write(f"alr: warning: {where}: {words}; accepted\n")


# What a re-plan from a CSV file is told when its tasks' changes do not explain it.
CSV_CHANGE_HINT = ("in a CSV plan a task's change goes in its change column, on the task's "
                   "first row, and each dropped task is a row of its own with dropped true "
                   "and its change")


def _build_refusal(why: str, change_rule: bool, from_file: str,
                   lines: dict[str, int]) -> Refusal:
    """A builder's refusal (``why``, its own sentence). For a CSV file it names the file,
    and the line of the task it is about (that task's first row, or its dropped row) and
    the column (``change`` for a change rule, ``plans.PlanChangeError``, else ``task``),
    and a change rule says where a CSV plan gives a change."""
    form = plans.plan_file_form(from_file)
    if form not in ("csv", "xlsx"):
        return Refusal(f"{why}; nothing was written")
    where = visible(from_file)
    unit = "line" if form == "csv" else f"{plan_workbook.PLAN_TAB} tab row"
    for name in sorted(lines, key=len, reverse=True):
        if why.startswith((f"task {name} ", f"task {name}:", f"dropped task {name} ",
                           f"dropped task {name}:")):
            where += f" {unit} {lines[name]}, column {'change' if change_rule else 'task'}"
            break
    hint = f"; {CSV_CHANGE_HINT}" if change_rule else ""
    return Refusal(f"{where}: {why}{hint}; nothing was written")


# ------------------------------------------------------------------ money for people

def usd(figure: Any) -> str:
    """A figure as dollars: two places at least, never rounded, thousands grouped."""
    value = figure if isinstance(figure, Decimal) else Decimal(str(figure))
    if value.as_tuple().exponent > -2:          # type: ignore[operator]
        with localcontext(plans.EXACT_CONTEXT):    # a sum of products may pass 28 digits
            value = value.quantize(Decimal("0.01"))
    return f"${value:,f}"


def baseline_value(task: dict[str, Any]) -> Decimal | None:
    """SPEC §9.1.1: the sum of hours x rate_usd; None when the baseline is not stated.

    Exact (``plans.figure_sum``): a valid plan's figures are bounded, so the sum
    is never rounded."""
    roles = task.get("human_baseline")
    if roles is None:
        return None
    return plans.figure_sum(plans.figure_product(role["hours"], role["rate_usd"])
                            for role in roles)


def budget_total(doc: dict[str, Any]) -> Decimal:
    """The budget at completion: the exact sum of the tasks' budget_usd."""
    return plans.figure_sum(task["budget_usd"] for task in doc["tasks"])


# ------------------------------------------------------------------ plan new / revise

def _write(sink: JsonlSink, doc: dict[str, Any]) -> None:
    ok, why = plans.validate(doc)
    if not ok:                              # never reached: the builders validate
        raise Refusal(f"not written: {why}")
    sink.append_line(plans.dumps(doc))


def _plan_line(doc: dict[str, Any], sink: JsonlSink) -> str:
    n = len(doc["tasks"])
    return (f"wrote plan {doc['project']} ({doc['cost_basis']}) version {doc['plan_version']}: "
            f"{n} task{'s' if n != 1 else ''}, budget {usd(budget_total(doc))} "
            f"{doc['cost_basis']}, issued by {visible(doc['issued_by'])} at {doc['issued_at']}, "
            f"to {visible(sink.path)}")


def cmd_plan_new(args: argparse.Namespace, out: TextIO) -> int:
    who = _principal(args, "issued_by")
    from_file = _from_file(args.from_file)
    explicit = _explicit_project(args.project, from_file)
    data, lines, named = _read_plan_file(from_file, explicit)
    project = _plan_project(explicit, named)
    check_task_tags(data, list_files(args), sys.stderr)
    sink = _sink(args)
    with _Lock(sink):
        held = Held(read_plan_documents([sink.path]))
        try:
            doc = plans.build_plan(data, project=project, cost_basis=args.basis, plan_version=1,
                                   issued_at=now(), issued_by=who, reason=args.reason)
        except plans.PlanError as exc:
            raise _build_refusal(f"{exc}", isinstance(exc, plans.PlanChangeError),
                                 from_file, lines) from exc
        taken = held.taken(plans.PLAN_SCHEMA, plans.plan_key, (project, args.basis))
        if taken:
            # The same command run again: a no-op only while version 1 is the only
            # version (the latest); never judged against an earlier version.
            first = held.plans.get((project, args.basis, 1))
            if taken == [1] and first is not None and first.doc is not None and \
                    plans.same_content(plans.plan_payload(doc), plans.plan_payload(first.doc)):
                out.write(f"plan {project} ({args.basis}) version 1 already holds this content "
                          f"({visible(first.where[0])}); nothing was written\n")
                return 0
            raise Refusal(f"a plan exists for {project} ({args.basis}) in {visible(sink.path)}, "
                          f"version{'s' if len(taken) > 1 else ''} "
                          + ", ".join(str(n) for n in taken)
                          + "; use alr plan revise; nothing was written")
        _write(sink, doc)
    out.write(_plan_line(doc, sink) + "\n")
    return 0


def cmd_plan_revise(args: argparse.Namespace, out: TextIO) -> int:
    who = _principal(args, "issued_by")
    if not args.reason.strip():
        raise UsageError("--reason: say why this version is issued")
    from_file = _from_file(args.from_file)
    explicit = _explicit_project(args.project, from_file)
    data, lines, named = _read_plan_file(from_file, explicit)
    project = _plan_project(explicit, named)
    check_task_tags(data, list_files(args), sys.stderr)
    sink = _sink(args)
    with _Lock(sink):
        held = Held(read_plan_documents([sink.path]))
        taken = held.taken(plans.PLAN_SCHEMA, plans.plan_key, (project, args.basis))
        if not taken:
            raise Refusal(f"{visible(sink.path)} holds no plan for {project} ({args.basis}); "
                          "use alr plan new; nothing was written")
        head = (project, args.basis)
        last = taken[-1]
        if last < 1:                    # refused, naming the line that holds it
            held.next_number(plans.PLAN_SCHEMA, plans.plan_key, head, "version")
        previous = held.plans.get((project, args.basis, last))
        if previous is None or previous.doc is None:
            why = "in conflict (two different documents)" if previous is not None else "invalid"
            raise Refusal(f"version {last} of {project} ({args.basis}) is {why}; "
                          "alr check lists it; nothing was written")
        # The same command run again: the last version is what it would have written.
        before = held.plans.get((project, args.basis, last - 1))
        if before is not None and before.doc is not None:
            try:
                again = plans.build_plan(data, project=project, cost_basis=args.basis,
                                         plan_version=last, issued_at=now(), issued_by=who,
                                         reason=args.reason, previous=before.doc)
            except plans.PlanError:
                again = None
            if again is not None and plans.same_content(plans.plan_payload(again),
                                                        plans.plan_payload(previous.doc)):
                out.write(f"plan {project} ({args.basis}) version {last} already holds this "
                          f"content ({visible(previous.where[0])}); nothing was written\n")
                return 0
        version = held.next_number(plans.PLAN_SCHEMA, plans.plan_key, head, "version")
        try:
            doc = plans.build_plan(data, project=project, cost_basis=args.basis,
                                   plan_version=version, issued_at=now(), issued_by=who,
                                   reason=args.reason, previous=previous.doc)
        except plans.PlanError as exc:
            raise _build_refusal(f"{exc}", isinstance(exc, plans.PlanChangeError),
                                 from_file, lines) from exc
        _write(sink, doc)
    out.write(_plan_line(doc, sink) + "\n")
    return 0


def cmd_plan_template(args: argparse.Namespace, out: TextIO) -> int:
    """One form with ``--format`` (a file ``--from`` takes as it is), else all three,
    labelled."""
    if args.format:
        out.write(TEMPLATES[args.format])
        return 0
    out.write("# plan.json (every Python): alr plan template --format json > plan.json\n")
    out.write(JSON_TEMPLATE)
    out.write("\n# plan.toml (Python 3.11+): alr plan template --format toml > plan.toml\n")
    out.write(TOML_TEMPLATE)
    out.write("\n# plan.csv (every Python; a spreadsheet saved as CSV): "
              "alr plan template --format csv > plan.csv\n")
    out.write(CSV_TEMPLATE)
    return 0


# ------------------------------------------------------------------ alr plan (the interview)
#
# ``alr plan`` with no subcommand asks for a plan, one question at a time, on a
# terminal. Each answer is checked as it is given, by the validators every plan file
# goes through (``plans``), and an answer they refuse is asked again with the reason.
# Every question is asked before anything is written: Ctrl-C or the end of input at
# any question writes nothing. Then the plan file is saved, and issued, on a yes,
# through ``cmd_plan_new`` or ``cmd_plan_revise``, the functions ``--from`` runs.
# The questions are read through ``reader`` (``input`` by default) and the terminal
# test is ``isatty``; both are passed in, so tests never need a terminal.

# The project the alr plan interview offers as its first answer.
ENV_PROJECT = "ALR_PROJECT"
DEFAULT_PLAN_FILE = "plan.json"
NOT_A_TERMINAL = ("alr plan with no subcommand asks questions on a terminal, and stdin or "
                  "stdout is not one; write a plan file and run alr plan new --from FILE "
                  "(alr plan template prints one)")


def _terminal() -> bool:
    """Whether stdin and stdout are both terminals."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):            # closed or replaced streams
        return False


class _Asker:
    """One question at a time: an answer the check refuses is asked again, with why."""

    def __init__(self, reader: Callable[[str], str], out: TextIO) -> None:
        self.reader = reader
        self.out = out

    def ask(self, question: str, check: Callable[[str], Any], default: str | None = None) -> Any:
        prompt = f"{question} [{default}]: " if default else f"{question}: "
        while True:
            answer = self.reader(prompt).strip()
            if not answer and default:
                answer = default
            try:
                return check(answer)
            except (plans.PlanError, UsageError) as exc:
                self.out.write(f"  {refusal_text(exc)}; try again\n")

    def yes(self, question: str) -> bool:
        """A yes or no question; a blank answer is no."""
        def check(answer: str) -> bool:
            if answer.lower() in ("y", "yes"):
                return True
            if answer.lower() in ("", "n", "no"):
                return False
            raise plans.PlanError("answer y or n")
        return self.ask(question + " (y/N)", check)

    def choice(self, question: str, choices: tuple[str, ...]) -> str:
        def check(answer: str) -> str:
            if answer not in choices:
                raise plans.PlanError(f"{plans.short(answer)} is not one of "
                                      + ", ".join(choices))
            return answer
        return self.ask(f"{question} ({', '.join(choices)})", check)


def _required(name: str) -> Callable[[str], str]:
    def check(answer: str) -> str:
        if not answer:
            raise plans.PlanError(f"{name} is required")
        return answer
    return check


# The interview's words for each planned tag key.
TAG_QUESTIONS = (("client", "client"), ("cost_center", "cost center"),
                 ("work_type", "type of work"))


def tag_choices(project: str, lists: dict[str, Any] | None = None
                ) -> dict[str, tuple[list[tuple[str, str | None]], str | None]]:
    """Per planned tag key: the values the interview offers, numbered (each list file's
    codes with their names, the config list's additions, the starter work types and
    ``work_types``), and the project's default from the project list (client and
    cost_center only; None for work_type, or when the list names none)."""
    from alr_emit import tag_lists
    from alr_emit.viewer import ev

    cfg = _here_config()
    values = cfg.values if cfg is not None else {}
    if lists is None:
        lists = {key: tag_lists.quiet_list(key) for key in tag_lists.LIST_FILES}
    row = ev.project_rows().get(project)
    out: dict[str, tuple[list[tuple[str, str | None]], str | None]] = {}
    for key, _ in TAG_QUESTIONS:
        names = lists[key].names() if key in lists and lists[key] is not None else {}
        offered = [(v, names.get(v)) for v in tag_lists.valid_values(key, values, lists)]
        default = ev.planned_value({}, key, row)
        out[key] = (offered, default)
    return out


def _ask_tag(ask: _Asker, key: str, label: str,
             offered: list[tuple[str, str | None]], default: str | None) -> str | None:
    """One planned tag: a number of the choices listed, a value of its own, or blank (the
    project's default applies, or it is left unset). Checked as a plan file's value is."""
    for i, (value, name) in enumerate(offered, 1):
        ask.out.write(f"    {i:>2}  {visible(value)}" + (f" ({visible(name)})" if name else "")
                      + "\n")
    blank = (f"blank: the project's, {visible(default)}" if default is not None
             else "blank: none")
    span = f"1 to {len(offered)} or " if offered else ""

    def check(answer: str) -> str | None:
        if not answer:
            return None
        if answer.isdigit() and answer.isascii() and offered:
            if not 1 <= int(answer) <= len(offered):
                raise plans.PlanError(f"{answer} is not a choice (1 to {len(offered)})")
            return offered[int(answer) - 1][0]
        return plans.check_tag_value(key, answer)

    return ask.ask(f"  {label} ({span}a {key} value; {blank}; optional)", check)


def _ask_task(ask: _Asker, project: str, held: list[str], n: int,
              previous: dict[str, Any] | None,
              tags: dict[str, tuple[list[tuple[str, str | None]], str | None]] | None = None
              ) -> dict[str, Any]:
    """One task, every answer checked as the plan file reader checks it. After its
    budget and dates it asks its client, cost center and type of work (``tags``, from
    ``tag_choices``), each optional; a blank answer leaves it to the project's default or
    unset. On a re-plan
    (``previous``: the version in force) a task that is new or differs from it asks its
    change, by the rules of ``plans.build_plan``."""
    def name(answer: str) -> str:
        task = _required("the task name")(answer)
        task = task if ":" in task else f"{project}:{task}"
        plans.check_task(task, "task")
        if task in held:
            raise plans.PlanError(f"task {task} is already in this plan")
        return task

    def budget(answer: str) -> str:
        plans.money(_required("the budget")(answer), "budget_usd", places=plans.BUDGET_PLACES)
        return answer

    def figure(member: str) -> Callable[[str], str]:
        def check(answer: str) -> str:
            plans.money(_required(member)(answer), member)
            return answer
        return check

    def start(answer: str) -> str | None:
        return plans.planned_date(answer, "planned_start") if answer else None

    entry: dict[str, Any] = {"task": ask.ask(f"task {n}: name (a bare name becomes "
                                             f"{project}:NAME)", name)}
    entry["budget_usd"] = ask.ask("  budget in USD", budget)
    begins = ask.ask("  planned start, a UTC day YYYY-MM-DD (blank: no dates)", start)
    if begins is not None:
        def finish(answer: str) -> str:
            ends = plans.planned_date(_required("the planned finish (or neither date)")(answer),
                                      "planned_finish")
            if plans.finish_before_start(begins, ends):
                raise plans.PlanError(f"planned_finish {ends} is before planned_start {begins}")
            return ends
        entry["planned_start"] = begins
        entry["planned_finish"] = ask.ask("  planned finish, a UTC day YYYY-MM-DD", finish)
    for key, label in TAG_QUESTIONS:
        offered, default = (tags or {}).get(key, ([], None))
        value = _ask_tag(ask, key, label, offered, default)
        if value is not None:
            entry[key] = value
    roles: list[dict[str, str]] = []
    while True:
        where = f"task {entry['task']}: role {len(roles) + 1}"
        role = ask.ask(f"  by-hand baseline: role {len(roles) + 1} (blank: no more roles)",
                       lambda answer, where=where: plans.check_free_text_length(answer, where))
        if not role:
            break
        roles.append({"role": role,
                      "hours": ask.ask(f"    {role}: hours", figure("hours")),
                      "rate_usd": ask.ask(f"    {role}: rate per hour in USD",
                                          figure("rate_usd"))})
    entry["human_baseline"] = roles

    def method(answer: str) -> str:
        if answer not in plans.BASELINE_METHODS:
            raise plans.PlanError(f"{plans.short(answer)} is not one of "
                                  + ", ".join(plans.BASELINE_METHODS))
        return answer

    entry["baseline_method"] = ask.ask("  baseline method (" + ", ".join(plans.BASELINE_METHODS)
                                       + ")", method, "estimate")
    noted = f"task {entry['task']}: baseline_note"
    if roles:
        note = ask.ask("  baseline note: where the hours and rates come from (optional)",
                       lambda answer: plans.check_free_text_length(answer, noted))
    else:
        note = ask.ask("  baseline note: no role means no human effort of its own; say why",
                       lambda answer: plans.check_free_text_length(
                           _required("a note (a task with no role needs one)")(answer), noted))
    if note:
        entry["baseline_note"] = note
    # The whole task by the file's rules, as the file readers check each task (no plan is
    # built here: the plan is issued only by cmd_plan_new or cmd_plan_revise).
    built = plans._task_from_file(entry, 1, 1)
    if previous is not None:
        old = {t["task"]: t for t in previous["tasks"]}.get(entry["task"])
        if plans.differs(built, old):
            def change(answer: str) -> str:
                if answer not in plans.CHANGES:
                    raise plans.PlanError(f"{plans.short(answer)} is not one of "
                                          + ", ".join(plans.CHANGES))
                if answer == "schedule" and plans.moves_money(built, old):
                    raise plans.PlanError("schedule moves no money, but this task's budget "
                                          "or baseline moved (or it is new); use scope, "
                                          "re_estimate or basis")
                return answer
            what = "is new" if old is None else (f"differs from version "
                                                 f"{previous['plan_version']}")
            entry["change"] = ask.ask(f"  this task {what}: why ("
                                      + ", ".join(plans.CHANGES) + ")", change)
    return entry


def _ask_path(ask: _Asker) -> tuple[Path, bool]:
    """Where to save the plan file, and whether an existing file may be overwritten."""
    def where(answer: str) -> Path:
        # Only what the advice names, on every Python: a name ending in .json (read as
        # JSON by plan_file_form), never the other forms this Python could read.
        if not answer.lower().endswith(".json"):
            raise plans.PlanError("the plan is saved as JSON: give a name ending in .json")
        return Path(answer)

    while True:
        path = ask.ask("save the plan file as", where,
                       str(configured_plan_file() or DEFAULT_PLAN_FILE))
        if not path.exists():
            return path, False
        if ask.yes(f"{visible(path)} exists; overwrite it?"):
            return path, True


def cmd_plan_interactive(args: argparse.Namespace, out: TextIO, *,
                         reader: Callable[[str], str] | None = None,
                         isatty: Callable[[], bool] | None = None) -> int:
    """``alr plan``: the interview (above). Exit 130 on Ctrl-C, 1 at the end of input,
    2 when stdin or stdout is not a terminal; else what issuing the plan returns."""
    if not (isatty or _terminal)():
        raise UsageError(NOT_A_TERMINAL)
    ask = _Asker(reader or input, out)
    try:
        answers = _interview(ask, args, out)
    except KeyboardInterrupt:
        out.write("\n")
        print("alr: interrupted; nothing was written", file=sys.stderr)
        return 130
    except EOFError:
        out.write("\n")
        print("alr: end of input; nothing was written", file=sys.stderr)
        return 1
    return _save_and_issue(args, out, *answers)


def _interview(ask: _Asker, args: argparse.Namespace,
               out: TextIO) -> tuple[dict[str, Any], str, str, Path, bool, tuple[bool, Any]]:
    from alr_emit.costmap import ENV_COST_BASIS

    out.write("A plan: a project's budget, task by task (alr plan template shows the file "
              "it writes).\n")
    env_project = configured_project() or os.environ.get(ENV_PROJECT, "")
    project = ask.ask("project (the value of its project: tag)",
                      lambda answer: plans.check_project(_required("the project")(answer),
                                                         "project"),
                      env_project if plans.valid_project(env_project) else None)
    env_basis = os.environ.get(ENV_COST_BASIS, "")

    def basis(answer: str) -> str:
        if answer not in plans.COST_BASES:
            raise plans.PlanError("the cost basis is " + " or ".join(plans.COST_BASES))
        return answer

    cost_basis = ask.ask("cost basis (metered or api-equivalent)", basis,
                         env_basis if env_basis in plans.COST_BASES else None)
    # A plan the sink already holds for the project and basis: this is its next version.
    sink = JsonlSink(args.interview_file)
    held = Held(read_plan_documents([sink.path], refuse_unreadable=False))
    revise = bool(held.taken(plans.PLAN_SCHEMA, plans.plan_key, (project, cost_basis)))
    latest = plans.latest(held.plans, project, cost_basis)
    previous = latest.doc if latest is not None else None
    if previous is not None:
        out.write(f"{project} ({cost_basis}) has a plan, version {previous['plan_version']} "
                  f"(alr plan show --project {project}): this one is the next version, so a "
                  "task that is new or differs from it says why\n")
    tags = tag_choices(project)
    tasks: list[dict[str, Any]] = []
    while True:
        try:
            tasks.append(_ask_task(ask, project, [t["task"] for t in tasks], len(tasks) + 1,
                                   previous, tags))
        except plans.PlanError as exc:              # the whole task: asked again
            out.write(f"  {refusal_text(exc)}; the task is asked again\n")
            continue
        if not ask.yes("add another task?"):
            break
    data: dict[str, Any] = {"tasks": tasks}
    names = {t["task"] for t in tasks}
    dropped = [{"task": t["task"],
                "change": ask.choice(f"task {t['task']} of version {previous['plan_version']} "
                                     "is dropped: why", plans.DROP_CHANGES)}
               for t in (previous["tasks"] if previous else []) if t["task"] not in names]
    if dropped:
        data["dropped_tasks"] = dropped
    out.write("\nThe plan file:\n" + plans.dumps(data, indent=2) + "\n")
    out.write(f"budget total: {usd(budget_total(data))} {cost_basis}\n\n")
    path, overwrite = _ask_path(ask)
    issue = None
    if ask.yes("issue it now?"):
        reason = ask.ask("why is this version issued",
                         lambda answer: plans.check_free_text_length(
                             _required("a reason")(answer), "reason")) if revise else None
        if args.interview_by is not None or os.environ.get(ENV_PRINCIPAL):
            who = _principal(argparse.Namespace(by=args.interview_by), "issued_by")
        else:
            who = ask.ask("who issues it (your name)",
                          lambda answer: _principal(argparse.Namespace(by=answer),
                                                    "issued_by"))
        issue = (who, reason)
    return data, project, cost_basis, path, overwrite, (revise, issue)


def _save_and_issue(args: argparse.Namespace, out: TextIO, data: dict[str, Any],
                    project: str, cost_basis: str, path: Path, overwrite: bool,
                    plan: tuple[bool, Any]) -> int:
    revise, issue = plan
    text = plans.dumps(data, indent=2) + "\n"
    try:
        with open(path, "w" if overwrite else "x", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except FileExistsError as exc:
        raise Refusal(f"{visible(path)} was created meanwhile; nothing was written") from exc
    except OSError as exc:
        raise Refusal(f"cannot write {visible(path)}: "
                      f"{exc.strerror or exception_detail(exc)}; nothing was written") from exc
    out.write(f"saved {visible(path)}\n")
    if issue is None:
        command = (f"alr plan {'revise' if revise else 'new'} --project {project} --basis "
                   f"{cost_basis} --from {visible(path)}"
                   + (" --reason WHY" if revise else ""))
        out.write(f"not issued; to issue it: {command}\n")
        return 0
    who, reason = issue
    run_args = argparse.Namespace(project=project, basis=cost_basis, from_file=str(path),
                                  by=who, reason=reason, file=args.interview_file)
    return (cmd_plan_revise if revise else cmd_plan_new)(run_args, out)


# ------------------------------------------------------------------ alr plan workbook

DEFAULT_WORKBOOK = "plan.xlsx"


def cmd_plan_workbook(args: argparse.Namespace, out: TextIO) -> int:
    """Write the planning workbook (``plan_workbook``), its Lists tab filled from the
    client and cost-center list files and the config lists. Never overwrites a file."""
    cfg = _here_config()
    values = cfg.values if cfg is not None else {}
    data = plan_workbook.build(**plan_workbook.lists_from(values, list_files(args)))
    path = Path(args.out or DEFAULT_WORKBOOK)
    try:
        with open(path, "xb") as f:
            f.write(data)
    except FileExistsError as exc:
        raise Refusal(f"{visible(path)} exists; name another file with --out; nothing was "
                      "written") from exc
    except OSError as exc:
        raise Refusal(f"cannot write {visible(path)}: "
                      f"{exc.strerror or exception_detail(exc)}; nothing was written") from exc
    out.write(f"wrote {visible(path)}: the {plan_workbook.PLAN_TAB} tab (fill one row per "
              f"task and role, then alr plan new --from {visible(path)}) and the "
              f"{plan_workbook.LISTS_TAB} tab (its drop-downs)\n")
    return 0


# ------------------------------------------------------------------ alr plan lists

LISTS_VERSION = 1


def lists_report(project: str | None, lists: dict[str, Any]) -> dict[str, Any]:
    """``alr plan lists --json``: per planned tag key, the values a plan task may name
    (``tag_choices``) and the project's default, when a project is named."""
    choices = tag_choices(project or "", lists)
    return {"plan_lists_version": LISTS_VERSION, "project": project,
            "lists": {key: {"values": [{"value": v, "name": n} for v, n in offered],
                            "default": default if project else None,
                            # the list file's problems and warnings, by file and line
                            "problems": [{"file": p.path, "line": p.line, "level": p.level,
                                          "message": p.message}
                                         for p in (getattr(lists.get(key), "problems", None)
                                                   or [])]}
                      for key, (offered, default) in choices.items()}}


def cmd_plan_lists(args: argparse.Namespace, out: TextIO) -> int:
    """The values a plan task's client, cost_center and work_type may take, numbered, and
    the project's defaults: what the interviews offer, with each list file's problems
    and warnings by file and line (exit 1 when a list file has a problem). Read-only."""
    project = args.project if args.project is not None else configured_project()
    if project is not None:
        project = _project(project)
    report = lists_report(project, list_files(args))
    bad = any(p["level"] == "problem" for item in report["lists"].values()
              for p in item["problems"])
    if args.json:
        out.write(plans.dumps(report, sort_keys=True, indent=2) + "\n")
        return 1 if bad else 0
    for key, label in TAG_QUESTIONS:
        item = report["lists"][key]
        default = (f"; the default for {visible(project)}: {visible(item['default'])}"
                   if item["default"] else "")
        out.write(f"{label} ({key}){default}:\n")
        for p in item["problems"]:
            where = f"{p['file']}:{p['line']}" if p["line"] else p["file"]
            out.write(f"  {p['level']}: {visible(where)}: {visible(p['message'])}\n")
        if not item["values"]:
            out.write("  none listed (any value; alr-clients.csv, alr-cost-centers.csv and "
                      "the config lists add them)\n")
        for i, entry in enumerate(item["values"], 1):
            name = f" ({visible(entry['name'])})" if entry["name"] else ""
            out.write(f"  {i:>2}  {visible(entry['value'])}{name}\n")
    return 1 if bad else 0


# ------------------------------------------------------------------ alr check

def check_lines(valid_plans: list[tuple[str, dict[str, Any]]],
                valid_acceptances: list[tuple[str, dict[str, Any]]],
                invalid: list[Any]) -> tuple[list[str], bool]:
    """``alr check``'s lines for plans and acceptances, and whether one is a problem.

    Problems: an invalid document, and a conflict (two different documents
    under one key: that version or seq is treated as missing, SPEC §9.1
    Identity, SPEC §9.2 Order). Warnings: a gap in a plan's versions (surfaced,
    never refused) and an unexplained change against the version before it
    (SPEC §9.1.2). Every string from a file is escaped.
    """
    lines: list[str] = []
    if not (valid_plans or valid_acceptances or invalid):
        return lines, False
    held_plans = plans.index(valid_plans, plans.plan_key)
    held_acc = plans.index(valid_acceptances, plans.acceptance_key)
    projects = {k[0] for k in held_plans} | {k[0] for k in held_acc}
    lines.append(f"{len(held_plans)} plan versions and {len(held_acc)} acceptances "
                 f"({len(projects)} project{'s' if len(projects) != 1 else ''}); "
                 "they change no total")
    lines += [f"problem: {visible(p)}" for p in invalid]
    for key, held in sorted(held_plans.items()):
        if held.conflict:
            lines.append(visible(
                f"problem: plan {key[0]} ({key[1]}) version {key[2]}: {len(held.docs)} different "
                f"documents ({', '.join(held.where)}); that version is treated as missing"))
    for key, held in sorted(held_acc.items()):
        if held.conflict:
            lines.append(visible(
                f"problem: acceptance of {key[1]} of {key[0]} seq {key[2]}: {len(held.docs)} "
                f"different documents ({', '.join(held.where)}); that seq is treated as missing"))
    for project, basis in sorted({k[:2] for k in held_plans}):
        versions = plans.versions(held_plans, project, basis)
        missing = plans.gaps(versions)
        if missing:
            several = len(missing) > 1 or missing[0][0] != missing[0][1]
            lines.append(visible(f"warning: plan {project} ({basis}): version"
                                 f"{'s' if several else ''} "
                                 + plans.gap_text(missing) + " missing (held: "
                                 + ", ".join(str(h.key[2]) for h in versions) + ")"))
        by_number = {h.key[2]: h for h in versions}
        for number, held in sorted(by_number.items()):
            before = by_number.get(number - 1)
            if held.doc is None or before is None or before.doc is None:
                continue
            for why in plans.unexplained_changes(held.doc, before.doc):
                lines.append(visible(f"warning: plan {project} ({basis}) version {number}: "
                                     f"unexplained change: {why}"))
    failed = any(line.startswith("problem: ") for line in lines)
    return lines, failed


# ------------------------------------------------------------------ plan show

def _show_item(held: Held, project: str, basis: str) -> dict[str, Any] | None:
    versions = plans.versions(held.plans, project, basis)
    if not versions:
        return None
    latest = plans.latest(held.plans, project, basis)
    item: dict[str, Any] = {
        "cost_basis": basis,
        "versions_held": [h.key[2] for h in versions],
        # [[first, last], ...]: each gap one interval, both ends missing
        "versions_missing": [list(gap) for gap in plans.gaps(versions)],
        "versions_in_conflict": [h.key[2] for h in versions if h.conflict],
        "plan_version": latest.key[2] if latest else None,
        "budget_usd": budget_total(latest.doc) if latest else None,
        "plan": latest.doc if latest else None,
    }
    return item


def show_report(held: Held, project: str, basis: str | None) -> dict[str, Any]:
    """``alr plan show --json``: the latest version of each basis, never summed."""
    items = [_show_item(held, project, b) for b in (plans.COST_BASES if basis is None
                                                     else (basis,))]
    return {"plan_show_version": SHOW_VERSION, "project": project,
            "plans": [i for i in items if i is not None]}


def _dates(task: dict[str, Any]) -> str:
    if task.get("planned_start") is None:
        return "-"
    return f"{task['planned_start']} to {task['planned_finish']}"


def _baseline(task: dict[str, Any]) -> str:
    roles = task.get("human_baseline")
    method = task.get("baseline_method")
    if roles is None:
        return f"not stated ({method} method only)" if method else "not stated"
    if roles == []:
        return f"no human effort ({method})"
    return (f"{usd(baseline_value(task))} {method}, {len(roles)} role"
            f"{'s' if len(roles) != 1 else ''}")


def held_words(numbers: list[int]) -> str:
    """``versions_held`` in words: every version number of the plan found in the files
    read (a valid document, one in conflict included), ``the files hold versions 1, 2``."""
    return (f"the files hold version{'s' if len(numbers) != 1 else ''} "
            + ", ".join(str(n) for n in numbers))


def show_lines(report: dict[str, Any]) -> list[str]:
    from alr_emit.viewer import render

    out: list[str] = []
    for item in report["plans"]:
        if out:
            out.append("")
        head = f"plan {visible(report['project'])} ({item['cost_basis']})"
        held = held_words(item["versions_held"])
        doc = item["plan"]
        if doc is None:
            out.append(f"{head}: no usable version ({held})")
        else:
            out.append(f"{head}: version {item['plan_version']} ({held}), issued "
                       f"{visible(doc['issued_at'])} by {visible(doc['issued_by'])}")
            if doc.get("reason"):
                out.append(f"  reason: {visible(doc['reason'])}")
            rows = [[visible(t["task"]), usd(t["budget_usd"]), _dates(t), _baseline(t),
                     t.get("change") or "-"] for t in doc["tasks"]]
            out += ["  " + line for line in render.table(
                ["task", "budget", "planned", "human baseline", "change"], rows)]
            for drop in doc.get("dropped_tasks") or []:
                out.append(f"  dropped: {visible(drop['task'])} ({drop['change']})")
            out.append(f"  budget: {usd(item['budget_usd'])} {item['cost_basis']}")
        if item["versions_missing"]:
            out.append("  missing versions: " + plans.gap_text(item["versions_missing"]))
        for n in item["versions_in_conflict"]:
            out.append(f"  version {n} is in conflict (different documents under one key) and "
                       "is treated as missing; alr check lists them")
    if len(report["plans"]) > 1:
        out += ["", "each basis is its own plan; their budgets are never added"]
    return out


def cmd_plan_show(args: argparse.Namespace, out: TextIO) -> int:
    from alr_emit.viewer.corpus import expand_paths

    project = _project(args.project)
    paths = expand_paths(args.files) if args.files else [resolve_sink_path()]
    report = show_report(Held(read_plan_documents(paths, refuse_unreadable=False)), project,
                         args.basis)
    if not report["plans"]:
        where = ", ".join(visible(p) for p in paths)
        raise Refusal(f"no plan for {project}"
                      + (f" ({args.basis})" if args.basis else "") + f" in {where}")
    if args.json:
        out.write(plans.dumps(report, sort_keys=True, indent=2) + "\n")
    else:
        out.writelines(line + "\n" for line in show_lines(report))
    return 0


# ------------------------------------------------------------------ the parsers

def run(func: Callable[[argparse.Namespace, TextIO], int], takes_by: bool = True,
        takes_file: str | None = "file") -> Callable:
    """Wrap a command so a usage error exits 2 with one line on stderr, and a ``--by``
    or a ``--file`` given before its subcommand is honoured or refused
    (``_plan_level_by``, ``_plan_level_file``)."""
    def wrapped(args: argparse.Namespace, out: TextIO) -> int:
        try:
            _plan_level_by(args, takes_by)
            _plan_level_file(args, takes_file)
            return func(args, out)
        except UsageError as exc:
            print(f"alr: {refusal_text(exc)}", file=sys.stderr)
            return 2
    return wrapped


def _plan_level_by(args: argparse.Namespace, takes_by: bool) -> None:
    """A ``--by`` given before a subcommand (``alr plan --by NAME new``) is that
    subcommand's own ``--by``; a subcommand that takes no ``--by`` refuses it. Never
    dropped. ``alr plan --by NAME`` alone (no subcommand) is the interview's."""
    given = getattr(args, "interview_by", None)
    command = getattr(args, "plan_command", None)
    if given is None or command is None:
        return
    if not takes_by:
        raise UsageError(f"alr plan {command} takes no --by (it issues nothing); "
                         f"remove the --by given before {command}")
    if args.by is None:
        args.by = given
    elif args.by != given:
        raise UsageError(f"--by is given twice, {plans.short(given)} before {command} "
                         f"and {plans.short(args.by)} after it; give it once")


def _plan_level_file(args: argparse.Namespace, takes_file: str | None) -> None:
    """A ``--file`` given before a subcommand (``alr plan --file F show``) is that
    subcommand's own file, as ``--by`` is (``_plan_level_by``): the sink of ``new`` and
    ``revise`` (``takes_file`` ``"file"``), the file ``show`` reads (``"files"``); a
    subcommand that reads or writes no file refuses it. Never dropped. ``alr plan --file
    F`` alone (no subcommand) is the interview's."""
    given = getattr(args, "interview_file", None)
    command = getattr(args, "plan_command", None)
    if given is None or command is None:
        return
    if takes_file is None:
        raise UsageError(f"alr plan {command} takes no --file (it reads and writes no file); "
                         f"remove the --file given before {command}")
    if takes_file == "files":
        named = list(getattr(args, "files", None) or [])
        if not named:
            args.files = [given]
        elif named != [given]:
            raise UsageError(f"the file to read is given twice, --file {plans.short(given)} "
                             f"before {command} and FILE after it; give it once")
        return
    if args.file is None:
        args.file = given
    elif args.file != given:
        raise UsageError(f"--file is given twice, {plans.short(given)} before {command} "
                         f"and {plans.short(args.file)} after it; give it once")


def list_options(q: argparse.ArgumentParser) -> None:
    """``--clients FILE`` and ``--cost-centers FILE``: the list files (``tag_lists``)."""
    q.add_argument("--clients", metavar="FILE",
                   help="the client list, alr-clients.csv (default: $ALR_CLIENTS, else "
                        "the OpenALR home's)")
    q.add_argument("--cost-centers", dest="cost_centers", metavar="FILE",
                   help="the cost-center list, alr-cost-centers.csv (default: "
                        "$ALR_COST_CENTERS, else the OpenALR home's)")


def add_parsers(sub: Any, common: Callable[..., None]) -> None:
    """``alr plan ...`` on the ``alr`` parser."""
    p = sub.add_parser(
        "plan", help="write or show a plan (a project's budget, SPEC section 9); alone, on a "
                     "terminal, it asks for one; plan files are JSON, CSV, TOML or .xlsx",
        description=("Write or show a plan: a project's budget, task by task (SPEC section "
                     "9). With no subcommand, on a terminal, alr plan asks for the plan one "
                     "question at a time, saves it as a plan file (plan.json) and can issue "
                     "it. A plan file for --from is JSON, CSV (one row per task and "
                     "baseline role) or an .xlsx workbook (its Plan tab; alr plan workbook "
                     "writes one) on every Python, or TOML on Python 3.11+; "
                     "alr plan template --format json|toml|csv prints each."))
    # With no subcommand: the interview (cmd_plan_interactive), on a terminal only.
    p.add_argument("--by", dest="interview_by", metavar="NAME",
                   help=f"alr plan alone: who issues it (default: ${ENV_PRINCIPAL}, else "
                        "it asks)")
    p.add_argument("--file", dest="interview_file", metavar="FILE",
                   help="alr plan alone: the sink to issue it to (default: the emitters' "
                        "record file)")
    p.set_defaults(func=run(cmd_plan_interactive))
    plan_sub = p.add_subparsers(dest="plan_command", required=False)

    def writer(q: argparse.ArgumentParser) -> None:
        q.add_argument("--project", help="the project: the value of its "
                                                        "project: tag (default: the project key)")
        q.add_argument("--basis", required=True, choices=plans.COST_BASES,
                       help="the cost basis the budget is stated in")
        q.add_argument("--from", dest="from_file", metavar="FILE",
                       help="the plan file: .json, .csv or .xlsx, or .toml on Python 3.11+ "
                            "(alr plan template prints each, alr plan workbook writes the "
                            ".xlsx); a planned date is a UTC day")
        q.add_argument("--by", help=f"who issues it (default: ${ENV_PRINCIPAL}; required)")
        q.add_argument("--file", metavar="FILE",
                       help="the sink to append to (default: the emitters' record file)")
        list_options(q)

    q = plan_sub.add_parser("new", help="issue version 1 of a plan")
    writer(q)
    q.add_argument("--reason", help="why this plan is issued")
    q.set_defaults(func=run(cmd_plan_new))

    q = plan_sub.add_parser("revise", help="issue the next version of a plan")
    writer(q)
    q.add_argument("--reason", required=True, help="why this version is issued")
    q.set_defaults(func=run(cmd_plan_revise))

    q = plan_sub.add_parser(
        "show", help="the latest version of a project's plans",
        description=("The latest version of a project's plan in each basis, and every "
                     "version number of that plan the files read hold (the files hold "
                     "versions 1, 2); a version missing below the latest is listed apart."))
    common(q)
    q.add_argument("--project", help="the project (default: the project key)")
    q.add_argument("--basis", choices=plans.COST_BASES,
                   help="one basis only (default: each basis, never added)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=run(cmd_plan_show, takes_by=False, takes_file="files"))

    q = plan_sub.add_parser(
        "workbook", help="write the planning workbook (.xlsx): a Plan tab and its Lists",
        description=("Write the planning workbook: a Plan tab whose columns are a CSV "
                     "plan's, with drop-downs for client, cost_center, work_type, "
                     "baseline_method, change and dropped, and a Lists tab they read, "
                     "filled from your client and cost-center list files and config lists. "
                     "alr plan new|revise --from plan.xlsx reads its Plan tab. Standard "
                     "library only; no macros."))
    q.add_argument("--out", metavar="FILE", help=f"the file to write (default: "
                                                 f"{DEFAULT_WORKBOOK}; never overwritten)")
    list_options(q)
    q.set_defaults(func=run(cmd_plan_workbook, takes_by=False, takes_file=None))

    q = plan_sub.add_parser(
        "lists", help="the values a task's client, cost_center and work_type may take",
        description=("The values a plan task's client, cost_center and work_type may take "
                     "(the client and cost-center list files' codes with their names, the "
                     "config lists, the starter work types), numbered as alr plan offers "
                     "them, and the project's default client and cost center from the "
                     "project list. Read-only."))
    q.add_argument("--project", help="the project whose defaults to name (default: the "
                                     "project key)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    list_options(q)
    q.set_defaults(func=run(cmd_plan_lists, takes_by=False, takes_file=None))

    q = plan_sub.add_parser("template", help="print an example plan file: JSON, TOML and CSV")
    q.add_argument("--format", choices=sorted(TEMPLATES),
                   help="print only this form, ready to save (default: all three, labelled)")
    q.set_defaults(func=run(cmd_plan_template, takes_by=False, takes_file=None))
