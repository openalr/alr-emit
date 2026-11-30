"""Support for the reserved-key tests: a journal written by an older release, and the
shipped schemas' verdict.

An older release journalled a turn's tags with no one-value rule for the reserved keys
(SPEC 2.3), so a turn line can hold two values of one. ``journal_two_values`` makes every
turn line journalled from then on hold two ``project:`` values, the way such a line reads.
``assert_shipped_schemas_accept`` runs documents through the spec's reference validator
(vendored under ``tests/fixtures/openalr_tools``) with the schemas the wheel ships.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from collections.abc import Iterable
from pathlib import Path

from alr_emit.session import SessionStore

ROOT = Path(__file__).resolve().parent.parent
TWO_VALUES = ("project:alpha", "project:beta")
RESERVED_KEYS = ("project", "task", "client", "cost_center", "work_type")


def as_written_tags(kw: dict) -> dict:
    """Take ``tags`` out of ``build_record`` keyword arguments, to set on the built record.

    The viewer and dashboard tests model record FILES, which any producer may have written
    with two values of one reserved key (SPEC 2.3: a consumer must still read such a record,
    ambiguous for that key); ``build_record`` itself keeps one. Returns ``{"tags": ...}``
    when ``kw`` held them, else ``{}``.
    """
    if "tags" not in kw:
        return {}
    tags = kw.pop("tags")
    return {"tags": list(tags) if tags is not None else None}


def journal_two_values(monkeypatch) -> None:
    """Every turn line journalled from now on also carries ``project:alpha project:beta``."""
    original = SessionStore.append_turn

    def append_turn(self, line):
        if isinstance(line.get("n"), int) and isinstance(line.get("tags"), list):
            line = {**line, "tags": [*line["tags"], *TWO_VALUES]}
        original(self, line)

    monkeypatch.setattr(SessionStore, "append_turn", append_turn)


def _reference_validator():
    name = "openalr_validate_reserved_keys"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, ROOT / "tests" / "fixtures" / "openalr_tools" / "validate.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    module = sys.modules[name]
    return module, module.load_validators(ROOT / "spec" / "schema")


def assert_shipped_schemas_accept(docs: Iterable[dict]) -> None:
    module, validators = _reference_validator()
    docs = list(docs)
    out = io.StringIO()
    valid, invalid = module.validate_stream([json.dumps(d) for d in docs], validators, out=out)
    assert (valid, invalid) == (len(docs), 0), out.getvalue()


def assert_one_value_per_reserved_key(record: dict) -> None:
    tags = record.get("tags") or []
    for key in RESERVED_KEYS:
        assert sum(t.startswith(key + ":") for t in tags) <= 1, (record.get("request_id"), tags)
