"""alr-emit — reference emitter for OpenALR Agent Labor Records (alr/0.1).

Builds, validates, and appends metadata-only records of agent work.
Runtime is pure stdlib; nothing here imports outside the standard library.
"""

from alr_emit.amendments import build_cost_correction, build_grade
from alr_emit.costmap import map_cost
from alr_emit.record import build_record
from alr_emit.sink import JsonlSink, resolve_sink_path
from alr_emit.validate import (
    validate_cost_correction,
    validate_grade,
    validate_record,
    validate_tag_event,
)

__all__ = [
    "JsonlSink",
    "build_cost_correction",
    "build_grade",
    "build_record",
    "map_cost",
    "resolve_sink_path",
    "validate_cost_correction",
    "validate_grade",
    "validate_record",
    "validate_tag_event",
]

__version__ = "0.1.0"
