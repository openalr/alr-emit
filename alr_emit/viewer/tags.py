"""The ``alr-tag/0.1`` tag grammar and event check used by the viewer.

Resolution itself (SPEC §3.3) is ``viewer.resolve.effective_tags``, the
port of the spec's reference consumer.
"""

from __future__ import annotations

import re
from typing import Any

from alr_emit.amendments import TAG_ACTIONS, TAG_SCHEMA
from alr_emit.viewer.resolve import is_rfc3339

# The tag grammar of rc-0.1a (case-sensitive, compared byte by byte). Use
# ``TAG_RE.fullmatch``: under ``match`` the ``$`` also allows a final newline.
TAG_PATTERN = r"^[A-Za-z0-9:_.-]{1,128}$"
TAG_RE = re.compile(TAG_PATTERN)


def _local_validate_tag(event: Any) -> tuple[bool, str]:
    """Interim ``alr-tag/0.1`` check, used until the package validator has one."""
    if not isinstance(event, dict):
        return False, "tag event must be an object"
    for name in ("alr_schema", "tag_id", "tag", "action", "request_id", "tagged_by", "tagged_at"):
        if name not in event:
            return False, f"missing required field {name!r}"
    if event["alr_schema"] != TAG_SCHEMA:
        return False, f"alr_schema must be {TAG_SCHEMA!r}"
    for name in ("tag_id", "tag", "request_id", "tagged_by", "tagged_at"):
        if not isinstance(event[name], str):
            return False, f"{name} must be a string"
    if not TAG_RE.fullmatch(event["tag"]):
        return False, f"tag must match {TAG_PATTERN}"
    if event["action"] not in TAG_ACTIONS:
        return False, f"action must be one of {TAG_ACTIONS}"
    if not is_rfc3339(event["tagged_at"]):
        return False, "tagged_at must be an RFC 3339 date-time with an offset"
    alr_id = event.get("alr_id")
    if alr_id is not None and (not isinstance(alr_id, str) or not alr_id):
        return False, "alr_id must be a non-empty string or null"
    reason = event.get("reason")
    if reason is not None and not isinstance(reason, str):
        return False, "reason must be a string or null"
    return True, ""


try:  # the package validator, once it carries alr-tag/0.1
    from alr_emit.validate import validate_tag_event  # type: ignore[attr-defined]
except ImportError:
    validate_tag_event = _local_validate_tag
