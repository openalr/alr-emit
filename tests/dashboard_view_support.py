"""Helpers for the tests that drive the Breakdown's controls on the fake page."""

from __future__ import annotations

from dashboard_page_support import heading_text, run_page, text_of, walk

from alr_emit.dashboard import site as site_module


def section_of(tree):
    return next(n for n in walk(tree) if n.get("tag") == "section" and n["children"]
                and heading_text(n["children"][0]) == "Breakdown")


def control(tree, ctl):
    return next(n for n in walk(section_of(tree)) if n.get("attrs", {}).get("data-ctl") == ctl)


def controls_named(tree, prefix):
    return [n for n in walk(section_of(tree)) if n.get("attrs", {}).get("data-ctl", "").startswith(prefix)]


def bad_texts(tree):
    return [text_of(n) for n in walk(section_of(tree)) if n.get("class") == "bad" and text_of(n)]


def note_texts(tree):
    return [text_of(n) for n in walk(section_of(tree)) if n.get("class") == "note"]


def data_of(site_dir):
    """The data document a built site holds, its sparse columns expanded to dense ones."""
    doc = site_module.read_data_js((site_dir / "data.js").read_text(encoding="utf-8"))
    for name, spec in doc.get("sparse", {}).items():
        column = [spec["default"]] * doc["rows"]
        for at, value in zip(spec["at"], spec["values"], strict=True):
            column[at] = value
        doc["columns"][name] = column
    return doc


def code_of(doc, dim, value):
    """The filter code of ``value`` in ``dim``: its dictionary index."""
    if dim in ("project", "task", "client", "cost_center", "work_type"):
        return doc["reserved_dicts"][dim].index(value)
    if dim == "tag":
        return doc["tag_dict"].index(value)
    return doc["dicts"][dim].index(value)


def drive(site_dir, *actions, fragment=""):
    page = run_page(site_dir, None, actions=list(actions), fragment=fragment)
    assert page["error"] is None, page["error"]
    return page


def open_and_pick(dim, *codes):
    """Actions that open a dimension's picker and check each code."""
    return [{"ctl": f"filter-toggle:{dim}", "click": True},
            *({"ctl": f"filter-opt:{dim}:{code}", "click": True} for code in codes)]
