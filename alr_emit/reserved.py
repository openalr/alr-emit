"""The tag keys the OpenALR spec reserves (SPEC 2.3), in one place.

A tag's key is the text before its first ``:``. A reserved key holds one
value per record: a record never carries two tags with the same reserved
key, and an add of a reserved-key tag replaces the key's value (SPEC 3.3.1
step 4). Every module that needs the list imports it from here, so the
emitter, the validator, the tag model and the viewer cannot disagree.

``work_type`` is the kind of work (plan, build, test, review, ...), across
tasks: in activity-based costing terms, the activity. It is reserved like
the other four, but it is not an accounting dimension: the journal export
and the GL map use only ``project``, ``task``, ``cost_center`` and
``client``.
"""

from __future__ import annotations

# Order is the display order of the reports (``alr summary --by``, the dashboard).
RESERVED_TAG_KEYS: tuple[str, ...] = ("project", "task", "client", "cost_center", "work_type")

# The spec's starter list of work_type values (SPEC 2.3). Values are free text:
# ``/alr-tag`` warns on a value on neither this list nor the configured
# ``work_types``, and refuses it only where the provisioned config sets
# ``tag_checks = "refuse"``.
WORK_TYPE_STARTER: tuple[str, ...] = ("plan", "build", "test", "review", "docs", "support",
                                      "research")
