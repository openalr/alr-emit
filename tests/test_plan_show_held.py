"""``alr plan show`` says in words which versions the files hold, and the help and the
README say what that list is. All plans here are synthetic."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from alr_emit.viewer import cli, plan_cli

STAMP = "2026-10-22T09:00:00Z"
PLAN = '{"tasks": [{"task": "P-1:a", "budget_usd": "1", "human_baseline": [], ' \
       '"baseline_method": "estimate", "baseline_note": "n"}]}'
README = Path(__file__).resolve().parent.parent / "MANUAL.md"


@pytest.fixture(autouse=True)
def fixed_clock_and_no_principal(monkeypatch):
    monkeypatch.setattr(plan_cli, "now", lambda: STAMP)
    monkeypatch.delenv("ALR_PRINCIPAL", raising=False)


def run(*argv):
    out = io.StringIO()
    code = cli.main([str(a) for a in argv], out=out)
    return code, out.getvalue()


def _v1(tmp_path: Path) -> Path:
    sink = tmp_path / "records.jsonl"
    path = tmp_path / "plan.json"
    path.write_bytes(PLAN.encode("utf-8"))
    assert run("plan", "new", "--project", "P-1", "--basis", "metered", "--from", path,
               "--file", sink, "--by", "owner-1")[0] == 0
    return sink


def test_one_version_held_is_said_in_words(tmp_path):
    sink = _v1(tmp_path)
    code, text = run("plan", "show", "--project", "P-1", sink)
    assert code == 0
    assert text.splitlines()[0] == (f"plan P-1 (metered): version 1 (the files hold version 1), "
                                    f"issued {STAMP} by owner-1")
    assert "held:" not in text


def test_a_plan_with_no_usable_version_says_which_versions_the_files_hold(tmp_path):
    sink = _v1(tmp_path)
    v1 = json.loads(sink.read_text(encoding="utf-8").splitlines()[0])
    with sink.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(v1, issued_by="someone-else")) + "\n")   # a conflict
    text = run("plan", "show", "--project", "P-1", sink)[1]
    assert text.splitlines()[0] == ("plan P-1 (metered): no usable version (the files hold "
                                    "version 1)")


def test_the_words_for_several_versions():
    assert plan_cli.held_words([1, 2, 4]) == "the files hold versions 1, 2, 4"
    assert plan_cli.held_words([3]) == "the files hold version 3"


def test_the_show_help_says_what_the_list_of_versions_is(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["plan", "show", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert ("The latest version of a project's plan in each basis, and every version number of "
            "that plan the files read hold (the files hold versions 1, 2); a version missing "
            "below the latest is listed apart.") in text


def test_the_readme_says_what_the_list_of_versions_is():
    flat = " ".join(README.read_text(encoding="utf-8").split())
    assert ("Beside the version it says which versions of that plan the files it read hold "
            "(`version 2 (the files hold versions 1, 2)`); a version missing below the latest "
            "is listed on its own line.") in flat
