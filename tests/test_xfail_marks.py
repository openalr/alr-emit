"""Expected failures are rare, named and conditional.

Every ``xfail`` mark in the suite is either strict (an unexpected pass fails the run) or
non-strict with a condition and a reason string that names that condition: a test that
may pass or fail on one commit must say on which platform and why, never fail quietly.

The one non-strict mark, ``syslog_support.OLD_OPENSSL_END``, is for a TLS receiver whose
prompt close, without a close_notify of its own, is the subject of the test. A receiver
that is only healthy (it accepts the certificate, or takes a re-run) holds its close
``CALM_S`` instead, so its test passes on every OpenSSL and carries no mark. The tests
the mark applies to are listed here exactly.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent

# file -> the tests that apply OLD_OPENSSL_END (their subject is a prompt close)
OLD_OPENSSL_END_TESTS = {
    "test_syslog_delivery.py": {
        "test_a_receiver_that_reads_everything_and_closes_cleanly_confirms_the_whole_run",
        "test_a_receiver_that_stalls_then_reads_on_confirms_the_whole_run",
        "test_a_prompt_receiver_in_a_process_of_its_own_confirms_one_record_runs",
        "test_a_fin_behind_session_tickets_after_our_end_confirms",
    },
}

# the tests whose healthy receiver holds its close instead of carrying the mark
HOLDS_ITS_CLOSE = {
    "test_syslog_delivery.py": {
        "rerun_and_check",
        "test_a_receiver_eof_that_came_before_ours_leaves_a_re_run_that_sends_all_again",
    },
    "test_syslog_tls.py": {
        "test_good_certificate_delivers",
        "test_good_certificate_by_name_delivers",
        "test_a_tls_1_2_only_receiver_still_works",
    },
}


def _sources():
    for path in sorted(TESTS.glob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _is_xfail(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "xfail" and \
        isinstance(node.value, ast.Attribute) and node.value.attr == "mark"


def _xfail_calls():
    """Every ``pytest.mark.xfail(...)`` call in the suite, with its file."""
    for path, tree in _sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_xfail(node.func):
                yield path, node
            elif _is_xfail(node) and not any(
                    isinstance(p, ast.Call) and p.func is node for p in ast.walk(tree)):
                yield path, None                     # a bare mark: no condition, no reason


def _keyword(call: ast.Call, name: str):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _words(node: ast.AST) -> set[str]:
    """The words (4 letters or more) of the names a condition reads."""
    words = set()
    for sub in ast.walk(node):
        name = sub.id if isinstance(sub, ast.Name) else sub.attr if isinstance(sub, ast.Attribute) else ""
        words.update(w.lower() for w in re.split(r"[_.]", name) if len(w) >= 4)
    return words


def test_every_non_strict_xfail_has_a_condition_and_a_reason_naming_it():
    seen = 0
    for path, call in _xfail_calls():
        where = path.name
        assert call is not None, f"{where}: a bare xfail mark (no condition, no reason)"
        seen += 1
        reason = _keyword(call, "reason")
        assert isinstance(reason, ast.Constant) and isinstance(reason.value, str) \
            and reason.value.strip(), f"{where}:{call.lineno}: an xfail without a reason string"
        strict = _keyword(call, "strict")
        if isinstance(strict, ast.Constant) and strict.value is True:
            continue
        condition = call.args[0] if call.args else _keyword(call, "condition")
        assert condition is not None and not isinstance(condition, ast.Constant), \
            f"{where}:{call.lineno}: a non-strict xfail with no condition"
        named = {w for w in _words(condition) if w in reason.value.lower()}
        assert named, (f"{where}:{call.lineno}: the reason does not name its condition "
                       f"(words {sorted(_words(condition))})")
    assert seen >= 2


def test_the_one_non_strict_mark_is_old_openssl_end():
    non_strict = []
    for path, call in _xfail_calls():
        strict = _keyword(call, "strict") if call is not None else None
        if not (isinstance(strict, ast.Constant) and strict.value is True):
            non_strict.append((path.name, call.lineno))
    assert [name for name, _ in non_strict] == ["syslog_support.py"], non_strict


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def _mentions(node: ast.AST, attr: str) -> bool:
    return any(isinstance(n, ast.Attribute) and n.attr == attr for n in ast.walk(node))


def test_the_old_openssl_mark_is_applied_only_where_a_prompt_close_is_the_subject():
    found: dict[str, set[str]] = {}
    for path, tree in _sources():
        if path.name == "syslog_support.py":
            continue
        for name, fn in _functions(tree).items():
            if _mentions(fn, "OLD_OPENSSL_END"):
                found.setdefault(path.name, set()).add(name)
        top = [n for n in tree.body if not isinstance(n, ast.FunctionDef)]
        assert not any(_mentions(n, "OLD_OPENSSL_END") for n in top), path.name
    assert found == OLD_OPENSSL_END_TESTS


def test_a_healthy_tls_receiver_holds_its_close_and_carries_no_mark():
    for path, tree in _sources():
        wanted = HOLDS_ITS_CLOSE.get(path.name)
        if not wanted:
            continue
        functions = _functions(tree)
        for name in sorted(wanted):
            fn = functions[name]
            holds = [kw for n in ast.walk(fn) if isinstance(n, ast.Call) for kw in n.keywords
                     if kw.arg == "hold_s" and isinstance(kw.value, ast.Attribute)
                     and kw.value.attr == "CALM_S"]
            assert holds, f"{path.name}: {name} has a receiver that does not hold its close"
            assert not _mentions(fn, "OLD_OPENSSL_END"), f"{path.name}: {name} is still marked"
