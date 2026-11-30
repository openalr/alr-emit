"""Plans and acceptances (SPEC §9): the pure builders and validators.

Golden tests: the spec's three plan examples (``plan-accepted.json``,
``plan-no-human-effort.json``, ``replan-withdrawal.json``, vendored unedited
under ``tests/fixtures/openalr_examples``) are rebuilt from JSON plan files
(and, where ``tomllib`` exists, from the same files in TOML) and command
values, and the documents built are compared with the examples'
byte for byte: in canonical form (sorted keys, compact) for every document,
and in the order written as well where the example lists its members in the
spec's table order. Numbers are compared as written (``6.0`` is not ``6``).

Every document built is checked against the vendored schemas, the spec 0.1
freeze's own copies, which accept a ``[]`` ``human_baseline``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from alr_emit import plans
from alr_emit.viewer import corpus

EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "openalr_examples"
SCHEMAS = Path(__file__).resolve().parent / "fixtures" / "openalr_tools" / "schema"

ACCEPTED_V1 = """
[[tasks]]
task = "ACME-2026-14:design"
budget_usd = "6.0"
planned_start = "2026-10-23"
planned_finish = "2026-10-24"
baseline_method = "estimate"
baseline_note = "illustrative contractor rate"

[[tasks.human_baseline]]
role = "senior engineer"
hours = 8
rate_usd = 150

[[tasks]]
task = "ACME-2026-14:build"
budget_usd = "20.0"
planned_start = "2026-10-25"
planned_finish = "2026-10-30"
baseline_method = "estimate"
baseline_note = "illustrative contractor rates"

[[tasks.human_baseline]]
role = "software engineer"
hours = 24
rate_usd = 120

[[tasks.human_baseline]]
role = "senior engineer"
hours = 4
rate_usd = 150
"""

ACCEPTED_V2 = (ACCEPTED_V1
               .replace('planned_start = "2026-10-25"', 'planned_start = "2026-10-26"')
               .replace('planned_finish = "2026-10-30"', 'planned_finish = "2026-10-31"')
               .replace('baseline_note = "illustrative contractor rates"',
                        'baseline_note = "illustrative contractor rates"\nchange = "schedule"'))

NO_HUMAN_V1 = """
# a task with people's hours, one stated as no human effort, one not stated
[[tasks]]
task = "ACME-2026-16:build"
budget_usd = "20.0"
planned_start = 2026-10-23          # a TOML date reads as the full-date
planned_finish = "2026-10-30"
baseline_method = "estimate"
baseline_note = "illustrative contractor rate"

[[tasks.human_baseline]]
role = "software engineer"
hours = 24
rate_usd = 120

[[tasks]]
task = "ACME-2026-16:orchestration"
budget_usd = "2.0"
planned_start = "2026-10-23"
planned_finish = "2026-10-30"
human_baseline = []
baseline_method = "estimate"
baseline_note = "no human effort of its own: the people's hours are counted in the build task"

[[tasks]]
task = "ACME-2026-16:docs"
budget_usd = "3.0"
planned_start = "2026-10-23"
planned_finish = "2026-10-30"
"""

REPLAN_V1 = """
[[tasks]]
task = "ACME-2026-15:spec"
budget_usd = "10.0"

[[tasks]]
task = "ACME-2026-15:review"
budget_usd = "4.0"

[[tasks]]
task = "ACME-2026-15:docs"
budget_usd = "3.0"
"""

REPLAN_V2 = """
[[tasks]]
task = "ACME-2026-15:spec"
budget_usd = "12.0"
change = "re_estimate"

[[tasks]]
task = "ACME-2026-15:review"
budget_usd = "4.0"

[[tasks]]
task = "ACME-2026-15:migrate"
budget_usd = "5.0"
change = "scope"

[[dropped_tasks]]
task = "ACME-2026-15:docs"
change = "scope"
"""

# The same plan files as JSON, the form every Python reads. plan-accepted's is written with
# JSON number literals (6.0, 150), which are read from their digits, never as binary floats;
# the others write figures as strings.
ACCEPTED_V1_JSON = """
{"tasks": [
  {"task": "ACME-2026-14:design", "budget_usd": 6.0,
   "planned_start": "2026-10-23", "planned_finish": "2026-10-24",
   "human_baseline": [{"role": "senior engineer", "hours": 8, "rate_usd": 150}],
   "baseline_method": "estimate", "baseline_note": "illustrative contractor rate"},
  {"task": "ACME-2026-14:build", "budget_usd": 20.0,
   "planned_start": "2026-10-25", "planned_finish": "2026-10-30",
   "human_baseline": [{"role": "software engineer", "hours": 24, "rate_usd": 120},
                      {"role": "senior engineer", "hours": 4, "rate_usd": 150}],
   "baseline_method": "estimate", "baseline_note": "illustrative contractor rates"}
]}
"""

ACCEPTED_V2_JSON = (ACCEPTED_V1_JSON
                    .replace('"planned_start": "2026-10-25", "planned_finish": "2026-10-30"',
                             '"planned_start": "2026-10-26", "planned_finish": "2026-10-31"')
                    .replace('"baseline_note": "illustrative contractor rates"}',
                             '"baseline_note": "illustrative contractor rates", '
                             '"change": "schedule"}'))

NO_HUMAN_V1_JSON = """
{"tasks": [
  {"task": "ACME-2026-16:build", "budget_usd": "20.0",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-30",
   "human_baseline": [{"role": "software engineer", "hours": 24, "rate_usd": 120}],
   "baseline_method": "estimate", "baseline_note": "illustrative contractor rate"},
  {"task": "ACME-2026-16:orchestration", "budget_usd": "2.0",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-30",
   "human_baseline": [], "baseline_method": "estimate",
   "baseline_note": "no human effort of its own: the people's hours are counted in the build task"},
  {"task": "ACME-2026-16:docs", "budget_usd": "3.0",
   "planned_start": "2026-10-23", "planned_finish": "2026-10-30"}
]}
"""

REPLAN_V1_JSON = """
{"tasks": [{"task": "ACME-2026-15:spec", "budget_usd": "10.0"},
           {"task": "ACME-2026-15:review", "budget_usd": "4.0"},
           {"task": "ACME-2026-15:docs", "budget_usd": "3.0"}]}
"""

REPLAN_V2_JSON = """
{"tasks": [{"task": "ACME-2026-15:spec", "budget_usd": "12.0", "change": "re_estimate"},
           {"task": "ACME-2026-15:review", "budget_usd": "4.0"},
           {"task": "ACME-2026-15:migrate", "budget_usd": "5.0", "change": "scope"}],
 "dropped_tasks": [{"task": "ACME-2026-15:docs", "change": "scope"}]}
"""

FILES = {
    "plan-accepted.json": [(ACCEPTED_V1_JSON, ACCEPTED_V1), (ACCEPTED_V2_JSON, ACCEPTED_V2)],
    "plan-no-human-effort.json": [(NO_HUMAN_V1_JSON, NO_HUMAN_V1)],
    "replan-withdrawal.json": [(REPLAN_V1_JSON, REPLAN_V1), (REPLAN_V2_JSON, REPLAN_V2)],
}
# Examples whose documents list their members in the spec's table order, which
# is the order the builders write.
IN_WRITTEN_ORDER = {"plan-accepted.json", "plan-no-human-effort.json"}


def example(name):
    """The example's documents, each read by the product's line parser
    (``corpus.parse_line``), as the viewer and the writers read a sink line."""
    text = (EXAMPLES / name).read_text(encoding="utf-8")
    decoder = json.JSONDecoder()
    docs, at = [], text.index("[") + 1
    while True:
        while text[at] in " \t\r\n,":
            at += 1
        if text[at] == "]":
            return docs
        _, end = decoder.raw_decode(text, at)
        doc, why = corpus.parse_line(text[at:end].encode("utf-8"))
        assert why is None, why
        docs.append(doc)
        at = end


def of(docs, schema):
    return [d for d in docs if d.get("alr_schema") == schema]


def canonical(doc):
    return plans.dumps(doc, sort_keys=True)


def build_all(name):
    """Each plan of the example built from its JSON file (and, with tomllib, its TOML file)."""
    built, previous = [], None
    for (json_text, toml_text), want in zip(FILES[name], of(example(name), plans.PLAN_SCHEMA)):
        args = dict(project=want["project"], cost_basis=want["cost_basis"],  # noqa: C408
                    plan_version=want["plan_version"], issued_at=want["issued_at"],
                    issued_by=want["issued_by"], reason=want.get("reason"), previous=previous)
        doc = plans.build_plan(plans.read_plan_json(json_text), **args)
        if plans._tomllib is not None:          # the TOML form builds the same document
            assert plans.dumps(plans.build_plan(plans.read_plan_toml(toml_text), **args)) == \
                plans.dumps(doc)
        built.append((doc, want))
        previous = doc
    return built


def load_schema(name):
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


def schema_valid(doc, schema):
    jsonschema = pytest.importorskip("jsonschema")
    as_json = json.loads(plans.dumps(doc))
    jsonschema.validate(as_json, schema, cls=jsonschema.Draft202012Validator)


# ------------------------------------------------------------------ golden

@pytest.mark.parametrize("name", sorted(FILES))
def test_the_plans_built_are_the_spec_examples_byte_for_byte(name):
    built = build_all(name)
    assert len(built) == len(FILES[name])
    for doc, want in built:
        assert canonical(doc) == canonical(want)
        if name in IN_WRITTEN_ORDER:
            assert plans.dumps(doc) == plans.dumps(want)


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_acceptances_built_are_the_spec_examples_byte_for_byte(name):
    for want in of(example(name), plans.ACCEPTANCE_SCHEMA):
        doc = plans.build_acceptance(
            project=want["project"], task=want["task"], seq=want["seq"],
            accepted_at=want["accepted_at"], accepted_by=want["accepted_by"],
            withdrawn=want["withdrawn"], grade=want.get("grade"),
            evidence=want.get("evidence"), reason=want.get("reason"))
        assert plans.dumps(doc) == plans.dumps(want)


def test_the_replan_computes_its_dropped_tasks_from_the_previous_version():
    (_, _), (v2, want) = build_all("replan-withdrawal.json")
    assert v2["dropped_tasks"] == [{"task": "ACME-2026-15:docs", "change": "scope"}]
    assert want["dropped_tasks"] == v2["dropped_tasks"]


@pytest.mark.parametrize("name", sorted(FILES))
def test_every_document_built_is_valid_against_the_schemas(name):
    plan_schema = load_schema("alr-plan-0.1.schema.json")
    for doc, _ in build_all(name):
        schema_valid(doc, plan_schema)
        assert plans.validate_plan(json.loads(plans.dumps(doc))) == (True, "")
    for doc in of(example(name), plans.ACCEPTANCE_SCHEMA):
        schema_valid(doc, load_schema("alr-acceptance-0.1.schema.json"))


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_validators_accept_every_example_document(name):
    for doc in example(name):
        if doc["alr_schema"] in plans.SCHEMAS:
            assert plans.validate(doc) == (True, ""), doc
    for doc in json.loads((EXAMPLES / name).read_text(encoding="utf-8")):   # floats too
        if doc["alr_schema"] in plans.SCHEMAS:
            assert plans.validate(doc) == (True, "")


# ------------------------------------------------------------------ money

@pytest.mark.parametrize("value, written", [
    ("1234.5", "1234.5"), ("1234.50", "1234.50"), ("6.0", "6.0"), (8, "8"), ("0", "0"),
    ("0.3", "0.3"), ("999999999999999", "999999999999999"), ("0.05", "0.05")])
def test_a_figure_is_written_as_the_decimal_given(value, written):
    assert plans.dumps(plans.money(value, "budget_usd", places=2)) == written


@pytest.mark.parametrize("value, fragment", [
    (0.1, "is a TOML float"),
    (0.30000000000000004, "is a TOML float"),        # what 0.1 + 0.2 is in binary
    (1234.5, "is a TOML float"),
    ("0.1+0.2", "is not a decimal figure"),
    ("-1", "is negative"),
    (-1, "is negative"),
    ("-0.00", "is negative"),
    ("1.234", "more than 2 decimal places"),
    ("1e3", "is not a decimal figure"),
    (" 1", "is not a decimal figure"),
    ("1,000", "is not a decimal figure"),
    ("NaN", "is not a decimal figure"),
    ("Infinity", "is not a decimal figure"),
    ("1234567890123456", "more than 15 significant digits"),
    (True, "a boolean is not a figure"),
    (None, "write a figure as a string or an integer"),
])
def test_a_budget_that_is_not_an_exact_decimal_is_refused(value, fragment):
    with pytest.raises(plans.PlanError) as exc:
        plans.money(value, "budget_usd", places=2)
    assert fragment in str(exc.value)


def test_hours_and_rates_take_more_places_than_a_budget():
    assert plans.money("1.125", "rate_usd") == Decimal("1.125")
    assert plans.money("0.75", "hours") == Decimal("0.75")
    with pytest.raises(plans.PlanError, match="is a TOML float"):
        plans.money(0.75, "hours")             # a Python float: what tomllib makes of one


def test_the_sum_of_budgets_is_exact():
    total = sum(plans.money(v, "b", places=2) for v in ("0.1", "0.2", "0.3"))
    assert total == Decimal("0.6") and plans.dumps(total) == "0.6"


# ------------------------------------------------------------------ the plan file

def plan(data, **kw):
    """Build version 1 (or ``kw``'s) from a plan file given as a dict, read as JSON text."""
    args = dict(project="P-1", cost_basis="metered", plan_version=1,  # noqa: C408
                issued_at="2026-10-22T09:00:00Z", issued_by="owner-1")
    args.update(kw)
    return plans.build_plan(plans.read_plan_json(json.dumps(data)), **args)


def task(name="t1", budget="1", **members):
    return {"task": name, "budget_usd": budget, **members}


def tasks(*items, **top):
    return {"tasks": list(items), **top}


ROLE = {"role": "r", "hours": 1, "rate_usd": "100"}


@pytest.mark.parametrize("members, fragment", [
    ({"planned_start": "2026-10-23"}, "give planned_start and planned_finish together"),
    ({"planned_finish": "2026-10-23"}, "give planned_start and planned_finish together"),
    ({"planned_start": "2026-10-24", "planned_finish": "2026-10-23"}, "is before planned_start"),
    ({"planned_start": "2026-10-23T10:00:00Z", "planned_finish": "2026-10-23T09:00:00Z"},
     "is before planned_start"),
    ({"planned_start": "2026-02-30", "planned_finish": "2026-03-01"}, "not an RFC 3339"),
    ({"planned_start": "2026-10-23T09:00:00", "planned_finish": "2026-10-24"}, "not an RFC 3339"),
    ({"planned_start": 20261023, "planned_finish": "2026-10-24"}, "not an RFC 3339"),
    ({"human_baseline": []}, "needs a baseline_method"),
    ({"human_baseline": [], "baseline_method": "estimate"}, "needs a non-empty baseline_note"),
    ({"human_baseline": [], "baseline_method": "estimate", "baseline_note": "  "},
     "needs a non-empty baseline_note"),
    ({"human_baseline": {"role": "r"}, "baseline_method": "estimate"}, "is a list of roles"),
    ({"baseline_method": "guess"}, "is not one of estimate"),
    ({"change": "scope"}, "a version-1 plan has nothing to change from"),
    ({"budget_total": "1"}, "unknown key"),
    ({"human_baseline": [{"role": "r", "hours": 1}], "baseline_method": "estimate"},
     "needs rate_usd"),
    ({"human_baseline": [dict(ROLE, role="")], "baseline_method": "estimate"},
     "must not be empty"),
    ({"human_baseline": [dict(ROLE, role=5)], "baseline_method": "estimate"},
     "write text as a string"),
    ({"human_baseline": [dict(ROLE, extra=1)], "baseline_method": "estimate"}, "unknown key"),
])
def test_a_bad_task_is_refused_with_its_reason(members, fragment):
    with pytest.raises(plans.PlanError) as exc:
        plan(tasks(task(**members)))
    assert fragment in str(exc.value)


def test_a_null_member_is_the_member_omitted():
    doc = plan(tasks(task(planned_start=None, planned_finish=None, change=None)),
               reason=None)
    assert doc["tasks"] == [{"task": "t1", "budget_usd": Decimal(1)}]


def test_dates_follow_the_spec_bounds():
    # a full-date finish ends at the end of its UTC day, so a same-day timestamp start is fine
    doc = plan(tasks(task(planned_start="2026-10-23T12:00:00Z", planned_finish="2026-10-23")))
    assert doc["tasks"][0]["planned_finish"] == "2026-10-23"
    same = plan(tasks(task(planned_start="2026-10-23", planned_finish="2026-10-23")))
    assert same["tasks"][0]["planned_start"] == "2026-10-23"
    stamp = plan(tasks(task(planned_start="2026-10-23T09:00:00Z",
                            planned_finish="2026-10-24T09:30:00+02:00")))
    assert (stamp["tasks"][0]["planned_start"], stamp["tasks"][0]["planned_finish"]) == (
        "2026-10-23T09:00:00Z", "2026-10-24T09:30:00+02:00")


def test_toml_dates_and_date_times_read_as_their_text():
    if plans._tomllib is None:
        pytest.skip("tomllib is 3.11+")
    text = ('[[tasks]]\ntask = "t1"\nbudget_usd = "1"\nplanned_start = 2026-10-23T09:00:00Z\n'
            "planned_finish = 2026-10-24T09:30:00+02:00\n")
    doc = plans.build_plan(plans.read_plan_toml(text), project="P-1", cost_basis="metered",
                           plan_version=1, issued_at="2026-10-22T09:00:00Z", issued_by="o")
    assert (doc["tasks"][0]["planned_start"], doc["tasks"][0]["planned_finish"]) == (
        "2026-10-23T09:00:00Z", "2026-10-24T09:30:00+02:00")
    local = text.replace("Z\n", "\n", 1)               # the start as a local date-time: no offset
    with pytest.raises(plans.PlanError, match="needs a UTC offset"):
        plans.build_plan(plans.read_plan_toml(local), project="P-1", cost_basis="metered",
                         plan_version=1, issued_at="2026-10-22T09:00:00Z", issued_by="o")


def test_a_plan_without_tasks_or_with_a_repeated_task_is_refused():
    with pytest.raises(plans.PlanError, match="at least one"):
        plan({})
    with pytest.raises(plans.PlanError, match="more than once: t1"):
        plan(tasks(task(), task()))


def test_a_plan_file_names_no_project_basis_version_or_principal():
    for key in ("project", "cost_basis", "plan_version", "issued_by", "issued_at", "reason"):
        with pytest.raises(plans.PlanError, match="unknown key"):
            plan(tasks(task(), **{key: "x"}))


def test_a_version_one_plan_drops_nothing():
    with pytest.raises(plans.PlanError, match="drops nothing"):
        plan(tasks(task(), dropped_tasks=[{"task": "t0", "change": "scope"}]))


# ------------------------------------------------------------------ the JSON form

def figure_of(text):
    """``budget_usd`` of a one-task JSON plan whose figure is written as ``text``."""
    data = plans.read_plan_json('{"tasks": [{"task": "t1", "budget_usd": ' + text + "}]}")
    return plan_from(data)["tasks"][0]["budget_usd"]


def plan_from(data):
    return plans.build_plan(data, project="P-1", cost_basis="metered", plan_version=1,
                            issued_at="2026-10-22T09:00:00Z", issued_by="owner-1")


@pytest.mark.parametrize("text, written", [
    ("6.0", "6.0"), ("1234.5", "1234.5"), ("1234.50", "1234.50"), ("8", "8"), ("0", "0"),
    ('"6.0"', "6.0"), ('"1234.5"', "1234.5"), ("0.1", "0.1"), ("999999999999999", "999999999999999"),
])
def test_a_json_number_is_read_from_its_digits_never_as_a_float(text, written):
    assert plans.dumps(figure_of(text)) == written


@pytest.mark.parametrize("text, fragment", [
    ("0.30000000000000004", "more than 15 significant digits"),   # the text 0.1 + 0.2 prints as
    ("1.005", "more than 2 decimal places"),
    ("1e3", "is not a decimal figure"),
    ("1.5E2", "is not a decimal figure"),
    ("-5", "is negative"),
    ("-0.0", "is negative"),
    ("-0", "is negative"),
    ("NaN", "NaN is not a figure"),
    ("Infinity", "Infinity is not a figure"),
    ("-Infinity", "-Infinity is not a figure"),
    ("1234567890123456", "more than 15 significant digits"),
    ("12345678901234.56", "more than 15 significant digits"),
    ("true", "a boolean is not a figure"),
    ("[1]", "write a figure as a string or an integer"),
    ('"0.1+0.2"', "is not a decimal figure"),
])
def test_a_json_figure_that_is_not_an_exact_decimal_is_refused(text, fragment):
    with pytest.raises(plans.PlanError) as exc:
        figure_of(text)
    assert fragment in str(exc.value)


def test_a_json_rate_or_hours_takes_more_places_but_not_more_digits():
    data = plans.read_plan_json(
        '{"tasks": [{"task": "t1", "budget_usd": 1, "baseline_method": "estimate", '
        '"human_baseline": [{"role": "r", "hours": 0.75, "rate_usd": 1.125}]}]}')
    role = plan_from(data)["tasks"][0]["human_baseline"][0]
    assert (role["hours"], role["rate_usd"]) == (Decimal("0.75"), Decimal("1.125"))
    assert plans.dumps(role) == '{"role":"r","hours":0.75,"rate_usd":1.125}'
    with pytest.raises(plans.PlanError, match="more than 15 significant digits"):
        plan_from(plans.read_plan_json(
            '{"tasks": [{"task": "t1", "budget_usd": 1, "baseline_method": "estimate", '
            '"human_baseline": [{"role": "r", "hours": 1, "rate_usd": 0.30000000000000004}]}]}'))


@pytest.mark.parametrize("member", ["hours", "rate_usd"])
def test_a_json_integer_minus_zero_in_a_role_is_refused_like_minus_zero_point_zero(member):
    for figure in ("-0", "-0.0"):
        hours, rate = (figure, "1") if member == "hours" else ("1", figure)
        text = ('{"tasks": [{"task": "t1", "budget_usd": 1, "baseline_method": "estimate", '
                f'"human_baseline": [{{"role": "r", "hours": {hours}, "rate_usd": {rate}}}]}}]}}')
        with pytest.raises(plans.PlanError, match=f"{member}: .* is negative"):
            plan_from(plans.read_plan_json(text))


@pytest.mark.parametrize("member, value", [
    ("task", "1.5"), ("task", "15"), ("baseline_note", "1.5"), ("change", "1.5"),
    ("planned_start", "1.5"),
])
def test_a_json_number_is_never_text(member, value):
    body = {"task": '"t1"', "budget_usd": '"1"', member: value}
    text = '{"tasks": [{' + ", ".join(f'"{k}": {v}' for k, v in body.items()) + "}]}"
    with pytest.raises(plans.PlanError):
        plan_from(plans.read_plan_json(text))


@pytest.mark.parametrize("text, fragment", [
    ('{"tasks": [], "tasks": []}', "is given twice in one JSON object"),
    ('{"tasks": [{"task": "t1", "budget_usd": 1, "budget_usd": 2}]}', "is given twice"),
    ("[]", "the file is one JSON object"),
    ('{"tasks": [', "not a JSON plan file"),
    ("", "not a JSON plan file"),
])
def test_a_json_file_that_is_not_one_plan_object_is_refused(text, fragment):
    with pytest.raises(plans.PlanError) as exc:
        plans.read_plan_json(text)
    assert fragment in str(exc.value)


# ------------------------------------------------------------------ the TOML form

def test_toml_is_read_only_where_tomllib_exists(monkeypatch):
    assert plans.plan_file_form("plan.json") == "json"
    assert plans.plan_file_form("PLAN.JSON") == "json"
    for name in ("plan.yaml", "plan", "plan.toml.bak"):
        with pytest.raises(plans.PlanInputUnsupported, match="ending in .json"):
            plans.plan_file_form(name)
    monkeypatch.setattr(plans, "_tomllib", None)               # Python 3.10
    for call in (lambda: plans.plan_file_form("plan.toml"),
                 lambda: plans.read_plan_toml('[[tasks]]\ntask = "t"\n'),
                 lambda: plans.read_plan_file("", "plan.toml")):
        with pytest.raises(plans.PlanInputUnsupported) as exc:
            call()
        assert "needs Python 3.11 or later" in str(exc.value)
        assert "write the plan as JSON" in str(exc.value)


def test_the_toml_form_reads_the_same_plan_as_the_json_form():
    if plans._tomllib is None:
        with pytest.raises(plans.PlanInputUnsupported, match="needs Python 3.11"):
            plans.read_plan_toml(ACCEPTED_V1)
        return
    assert plans.plan_file_form("plan.toml") == "toml"
    for name in FILES:
        build_all(name)                                         # asserts the two forms agree


def test_a_toml_float_budget_is_refused():
    if plans._tomllib is None:
        pytest.skip("tomllib is 3.11+")
    for figure in ("0.1", "0.30000000000000004", "1234.5"):
        text = f'[[tasks]]\ntask = "t1"\nbudget_usd = {figure}\n'
        with pytest.raises(plans.PlanError, match="is a TOML float"):
            plan_from(plans.read_plan_toml(text))
    with pytest.raises(plans.PlanError, match="not a TOML plan file"):
        plans.read_plan_toml("[[tasks]\n")


def test_there_is_no_toml_parser_of_our_own():
    source = (Path(plans.__file__)).read_text(encoding="utf-8")
    assert "_Toml" not in source and "parse_plan_toml" not in source


# ------------------------------------------------------------------ re-plans

def replan(v1, v2, **kw):
    first = plan(v1)
    return plan(v2, plan_version=2, previous=first, reason=kw.pop("reason", "r"), **kw)


@pytest.mark.parametrize("v2, fragment", [
    (tasks(task()), "nothing changed from version 1"),
    (tasks(task(change="scope")), "does not differ from version 1: remove its change"),
    (tasks(task(budget="2")), "differs from version 1: give its change"),
    (tasks(task(budget="2", change="schedule")), "moves no money"),
    (tasks(task(), task("t2")), "t2 is new: give its change"),
    (tasks(task(), task("t2", change="schedule")), "moves no money"),
    (tasks(task("t2", change="scope")), "holds t1, which this file drops"),
    (tasks(task("t2", change="scope"), dropped_tasks=[{"task": "t1", "change": "schedule"}]),
     "never schedule"),
    (tasks(task(), dropped_tasks=[{"task": "t1", "change": "scope"}]), "both held and dropped"),
    (tasks(task(), dropped_tasks=[{"task": "t9", "change": "scope"}]), "is not in version 1"),
])
def test_a_replan_explains_every_difference_and_nothing_else(v2, fragment):
    with pytest.raises(plans.PlanError) as exc:
        replan(tasks(task()), v2)
    assert fragment in str(exc.value)


def test_a_first_baseline_may_be_a_schedule_change_and_a_changed_one_may_not():
    first = tasks(task(baseline_method="estimate", change="schedule", human_baseline=[ROLE]))
    doc = replan(tasks(task()), first)
    assert doc["tasks"][0]["change"] == "schedule"
    v1 = tasks(task(baseline_method="estimate", human_baseline=[ROLE]))
    moved = tasks(task(baseline_method="estimate", change="schedule",
                       human_baseline=[dict(ROLE, rate_usd="120")]))
    with pytest.raises(plans.PlanError, match="moves no money"):
        replan(v1, moved)
    method_only = tasks(task(baseline_method="estimate"))
    with pytest.raises(plans.PlanError, match="moves no money"):
        replan(method_only, first)       # a baseline where only a method was carried


def test_a_note_alone_is_a_change_of_content_but_not_a_difference():
    v1 = tasks(task(baseline_method="estimate", baseline_note="a"))
    doc = replan(v1, tasks(task(baseline_method="estimate", baseline_note="b")))
    assert "change" not in doc["tasks"][0]


# ------------------------------------------------------------------ validators

def base_plan():
    (doc, _), _ = build_all("plan-accepted.json")
    return json.loads(plans.dumps(doc))


@pytest.mark.parametrize("mutate, fragment", [
    (lambda d: d["tasks"][0].update(budget_usd=-1), "budget_usd must be a number >= 0"),
    (lambda d: d["tasks"][0].update(budget_usd=float("nan")), "budget_usd must be a number"),
    (lambda d: d["tasks"][0].update(planned_finish="2026-10-22"), "is before planned_start"),
    (lambda d: d["tasks"][0].pop("planned_finish"), "go together"),
    (lambda d: d["tasks"].append(dict(d["tasks"][0])), "two tasks carry the same task"),
    (lambda d: d["tasks"][0].update(change="scope"), "version-1 plan's tasks carry no change"),
    (lambda d: d.update(dropped_tasks=[{"task": "x", "change": "scope"}]), "version-1"),
    (lambda d: d["tasks"][0].pop("baseline_method"), "needs a baseline_method"),
    (lambda d: d["tasks"][0].update(human_baseline=[], baseline_note=""),
     "needs a non-empty baseline_note"),
    (lambda d: d.update(issued_at="2026-10-22"), "issued_at"),          # a date, not a time
    (lambda d: d.update(issued_at="2026-10-22T09:00:00"), "issued_at"),
    (lambda d: d.update(project="P\n"), "project must match"),
    (lambda d: d.update(project="x" * 121), "project must match"),
    (lambda d: d["tasks"][0].update(task="t" + chr(0x202E)), "task must match"),
    (lambda d: d.update(cost_basis="unstated"), "cost_basis"),
    (lambda d: d.update(plan_version=0), "plan_version"),
    (lambda d: d.update(plan_version=True), "plan_version"),
    (lambda d: d.update(issued_by=""), "issued_by"),
    (lambda d: d.update(tasks=[]), "at least one task"),
])
def test_the_plan_validator_refuses_what_the_spec_makes_invalid(mutate, fragment):
    doc = base_plan()
    mutate(doc)
    ok, why = plans.validate_plan(doc)
    assert not ok and fragment in why


def test_a_dropped_task_is_never_schedule_and_never_also_held():
    doc = base_plan()
    doc["plan_version"] = 2
    doc["dropped_tasks"] = [{"task": "gone", "change": "schedule"}]
    assert not plans.validate_plan(doc)[0]
    doc["dropped_tasks"] = [{"task": doc["tasks"][0]["task"], "change": "scope"}]
    assert "both held and dropped" in plans.validate_plan(doc)[1]
    doc["dropped_tasks"] = [{"task": "gone", "change": "scope"}]
    assert plans.validate_plan(doc) == (True, "")


def test_the_acceptance_validator_and_builder():
    good = plans.build_acceptance(project="P", task="T", seq=1,
                                  accepted_at="2026-10-24T18:00:00Z", accepted_by="r1", grade=4)
    assert plans.validate_acceptance(good) == (True, "")
    for mutate, fragment in [
        (lambda d: d.update(withdrawn=True), "a withdrawal carries no grade"),
        (lambda d: d.update(grade=6), "grade"),
        (lambda d: d.update(grade=True), "grade"),
        (lambda d: d.update(seq=0), "seq"),
        (lambda d: d.update(withdrawn="no"), "withdrawn"),
        (lambda d: d.update(accepted_at="yesterday"), "accepted_at"),
        (lambda d: d.update(task="T\n"), "task must match"),
    ]:
        doc = dict(good)
        mutate(doc)
        ok, why = plans.validate_acceptance(doc)
        assert not ok and fragment in why
    with pytest.raises(plans.PlanError, match="no grade"):
        plans.build_acceptance(project="P", task="T", seq=2, accepted_at=good["accepted_at"],
                               accepted_by="r1", withdrawn=True, grade=3, reason="x")
    with pytest.raises(plans.PlanError, match="needs a reason"):
        plans.build_acceptance(project="P", task="T", seq=2, accepted_at=good["accepted_at"],
                               accepted_by="r1", withdrawn=True)


# ------------------------------------------------------------------ hostile values

@pytest.mark.parametrize("value", [
    "t" + chr(0x202E) + "x", "t" + chr(0x1B) + "[2J", "t\n", "t" + chr(0x200B), "x" * 3000,
    "", "caf" + chr(0xE9)])
def test_a_hostile_task_or_project_is_refused_and_the_message_is_escaped(value):
    for check in (plans.check_task, plans.check_project):
        with pytest.raises(plans.PlanError) as exc:
            check(value)
        message = str(exc.value)
        assert message.isascii() and message.isprintable()
        assert len(message) < 300


def test_task_names_are_ascii_so_nfc_cannot_make_two_names_one():
    # SPEC §9.1: no two tasks of one plan carry the same task. The tag grammar is
    # ASCII, so a composed and a decomposed spelling are both refused, and two
    # distinct ASCII names stay distinct under any Unicode normalization.
    composed, decomposed = "caf" + chr(0xE9), "cafe" + chr(0x301)
    for name in (composed, decomposed):
        assert not plans.valid_task(name)


def test_free_text_is_written_escaped_and_kept_as_data():
    hostile = "rev" + chr(0x202E) + "iew " + chr(0x1B) + "[2J " + chr(0x2028)
    doc = plans.build_acceptance(project="P", task="T", seq=1,
                                 accepted_at="2026-10-24T18:00:00Z", accepted_by="r1",
                                 reason=hostile, evidence=hostile)
    line = plans.dumps(doc)
    assert line.isascii() and "\n" not in line
    assert json.loads(line)["reason"] == hostile


@pytest.mark.parametrize("who", ["", " ", " owner", "owner" + chr(0x202E), "a" + chr(0x7) + "b"])
def test_a_principal_with_hidden_characters_is_refused(who):
    with pytest.raises(plans.PlanError):
        plans.principal(who, "accepted_by")


# ------------------------------------------------------------------ keys and conflicts

def test_a_resend_is_kept_once_and_a_different_document_is_a_conflict():
    a = base_plan()
    resend = json.loads(json.dumps(a))
    resend["tasks"][0]["budget_usd"] = 6        # 6 is 6.0: same content
    other = json.loads(json.dumps(a))
    other["tasks"][0]["budget_usd"] = 7
    held = plans.index([("f:1", a), ("f:2", resend)], plans.plan_key)
    (one,) = held.values()
    assert not one.conflict and one.where == ["f:1", "f:2"]
    held = plans.index([("f:1", a), ("f:2", other)], plans.plan_key)
    (one,) = held.values()
    assert one.conflict and one.doc is None
    assert plans.latest(held, a["project"], a["cost_basis"]) is None


def test_null_and_absent_are_the_same_content():
    a = base_plan()
    b = json.loads(json.dumps(a))
    b["reason"] = None
    b["tasks"][0]["change"] = None
    assert plans.same_content(a, b)


def test_versions_are_ordered_by_number_and_gaps_are_found():
    a = base_plan()
    v3 = dict(a, plan_version=3, issued_at="2026-01-01T00:00:00Z")   # earlier issued_at
    held = plans.index([("f:1", a), ("f:2", v3)], plans.plan_key)
    assert [h.key[2] for h in plans.versions(held, a["project"], a["cost_basis"])] == [1, 3]
    assert plans.latest(held, a["project"], a["cost_basis"]).key[2] == 3
    assert plans.gaps(held.values()) == [(2, 2)]


@pytest.mark.parametrize("numbers, intervals, text", [
    ([], [], ""),
    ([1, 2, 3], [], ""),
    ([3], [(1, 2)], "1 to 2"),
    ([1, 3, 4, 8], [(2, 2), (5, 7)], "2, 5 to 7"),
    ([2, 10 ** 12], [(1, 1), (3, 10 ** 12 - 1)], f"1, 3 to {10 ** 12 - 1}"),
])
def test_gaps_are_intervals_between_consecutive_held_numbers(numbers, intervals, text):
    held = [plans.Held(("P", "metered", n)) for n in numbers + numbers[:1]]   # a repeat is one
    assert plans.gaps(held) == intervals
    assert plans.gap_text(intervals) == text


def test_the_acceptance_state_is_decided_by_the_greatest_seq():
    docs = [d for d in example("replan-withdrawal.json")
            if d["alr_schema"] == plans.ACCEPTANCE_SCHEMA]
    held = plans.index([(str(i), d) for i, d in enumerate(docs)], plans.acceptance_key)
    accepted, last = plans.acceptance_state(held, "ACME-2026-15", "ACME-2026-15:spec")
    assert accepted and last.key[2] == 3
    first_two = [d for d in docs if d["task"] == "ACME-2026-15:spec" and d["seq"] < 3]
    held = plans.index([(str(i), d) for i, d in enumerate(first_two)], plans.acceptance_key)
    assert plans.acceptance_state(held, "ACME-2026-15", "ACME-2026-15:spec")[0] is False


def test_an_unexplained_change_is_reported():
    v1 = base_plan()
    v2 = json.loads(json.dumps(v1))
    v2["plan_version"] = 2
    v2["tasks"][0]["budget_usd"] = 9
    assert plans.unexplained_changes(v2, v1) == [
        "task ACME-2026-14:design differs from version 1 without a change"]
    v2["tasks"][0]["change"] = "schedule"
    assert plans.unexplained_changes(v2, v1) == [
        "task ACME-2026-14:design carries change schedule but its money moved"]
    v2["tasks"][0]["change"] = "re_estimate"
    assert plans.unexplained_changes(v2, v1) == []


# Non-ASCII digits, built with chr() so the source holds none.
ARABIC_INDIC = "".join(chr(0x0660 + i) for i in range(10))
FULL_WIDTH = "".join(chr(0xFF10 + i) for i in range(10))


@pytest.mark.parametrize("digits", [ARABIC_INDIC, FULL_WIDTH], ids=["arabic-indic", "full-width"])
def test_a_figure_takes_ascii_digits_only(digits):
    for text in (digits[1] + digits[2], "1." + digits[5], digits[3] + ".50"):
        with pytest.raises(plans.PlanError, match="is not a decimal figure"):
            plans.money(text, "budget_usd", places=2)
    with pytest.raises(plans.PlanError, match="is not a decimal figure"):
        plan(tasks(task(budget=digits[1] + digits[2])))
    with pytest.raises(plans.PlanError, match="hours: .* is not a decimal figure"):
        plan(tasks(task(human_baseline=[dict(ROLE, hours=digits[8])],
                        baseline_method="estimate")))
    with pytest.raises(plans.PlanError, match="rate_usd: .* is not a decimal figure"):
        plan(tasks(task(human_baseline=[dict(ROLE, rate_usd=digits[1] + "00")],
                        baseline_method="estimate")))


@pytest.mark.parametrize("digits", [ARABIC_INDIC, FULL_WIDTH], ids=["arabic-indic", "full-width"])
def test_a_date_takes_ascii_digits_only(digits):
    zero = digits[0]
    stamps = ["2026-11-02T1" + zero + ":00:00Z", "2026-11-02T10:00:0" + zero + "Z",
              "2026-11-02T10:00:00." + zero + "Z", "2026-11-02T10:00:00+0" + zero + ":00",
              "2026-11-02T10:" + zero + "0:00Z"]
    for stamp in stamps:
        assert not plans.is_timestamp(stamp), ascii(stamp)
        with pytest.raises(ValueError):
            plans.parse_datetime(stamp)
        with pytest.raises(plans.PlanError, match="is not an RFC 3339"):
            plans.planned_date(stamp, "planned_start")
        with pytest.raises(plans.PlanError, match="is not an RFC 3339"):
            plan(tasks(task(planned_start=stamp, planned_finish="2026-11-30")))
        doc = plan(tasks(task(planned_start="2026-11-02", planned_finish="2026-11-30")))
        doc["tasks"][0]["planned_start"] = stamp
        assert plans.validate_plan(doc)[0] is False
        doc = plan(tasks(task()))
        doc["issued_at"] = stamp
        assert plans.validate_plan(doc)[0] is False
        acceptance = plans.build_acceptance(project="P-1", task="t1", seq=1,
                                            accepted_at="2026-11-02T10:00:00Z",
                                            accepted_by="r")
        acceptance["accepted_at"] = stamp
        assert plans.validate_acceptance(acceptance)[0] is False
    for day in (digits[2] + "026-11-02", "2026-11-0" + digits[2]):
        assert not plans.is_full_date(day), ascii(day)


# ------------------------------------------------------------------ many tasks

def _cpu_seconds_per_call(call, span: float = 0.1) -> float:
    """The process time one ``call()`` takes: the best of three rounds, each repeating
    the call until the round has spent at least ``span`` seconds. Process time may count in
    coarse ticks (about 16 ms on Windows, whatever ``time.get_clock_info`` reports), so a
    single fast call can read as 0; a round of many ticks is measured to within a few
    per cent, and a small case is never read as free."""
    import time

    best = float("inf")
    for _ in range(3):
        calls = 0
        began = time.process_time()
        while True:
            call()
            calls += 1
            spent = time.process_time() - began
            if spent >= span:
                break
        best = min(best, spent / calls)
    return best


def test_the_held_and_dropped_check_is_linear_in_the_task_count():
    # The last review: a list for the held-names membership test made a revision of 9,999 held
    # and 10,000 dropped tasks quadratic. CPU time at eight times the tasks must be about
    # eight times as long, never about sixty-four.
    import copy

    base = plan(tasks(task("t0")))
    base["plan_version"] = 2

    def revise(held: int, dropped: int) -> dict:
        doc = copy.deepcopy(base)
        doc["tasks"] = [{**doc["tasks"][0], "task": f"P-1:h{i}"} for i in range(held)]
        doc["dropped_tasks"] = [{"task": f"P-1:d{i}", "change": "scope"} for i in range(dropped)]
        return doc

    def took(held: int, dropped: int) -> float:
        doc = revise(held, dropped)

        def call():
            ok, why = plans.validate_plan(doc)
            assert ok, why
        return _cpu_seconds_per_call(call)

    small, large = took(1250, 1250), took(9999, 10000)
    assert large < 25 * small, (small, large)
    both = revise(2, 2)
    both["dropped_tasks"][0]["task"] = "P-1:h1"
    assert plans.validate_plan(both) == (False, "task P-1:h1 is both held and dropped")


def test_the_duplicate_task_check_is_linear_in_the_task_count():
    # The fourth review: a count per name made a 50000-task JSON plan take 38.6 s. Eight
    # times the tasks must take about eight times as long, never about sixty-four.

    def took(n: int) -> float:
        data = {"tasks": [{"task": f"P-1:t{i}", "budget_usd": "1",
                           "baseline_method": "estimate"} for i in range(n)]}
        return _cpu_seconds_per_call(lambda: plans.build_plan(
            data, project="P-1", cost_basis="metered", plan_version=1,
            issued_at="2026-11-01T00:00:00Z", issued_by="o"))

    small, large = took(3000), took(24000)
    assert large < 25 * small, (small, large)
    data = {"tasks": [{"task": name, "budget_usd": "1", "baseline_method": "estimate"}
                      for name in ("P-1:b", "P-1:a", "P-1:b", "P-1:a", "P-1:c")]}
    with pytest.raises(plans.PlanError) as caught:
        plans.build_plan(data, project="P-1", cost_basis="metered", plan_version=1,
                         issued_at="2026-11-01T00:00:00Z", issued_by="o")
    assert str(caught.value) == "a task is given more than once: P-1:a, P-1:b"
