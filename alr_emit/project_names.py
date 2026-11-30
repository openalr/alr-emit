"""Project names: the name shown beside a project code. Display only.

A record names its project by its code, the ``project:`` tag's value, and keeps it
(the names change no record, no event and no figure). The names are read from the
user config's ``[projects]`` table, one ``code = "name"`` line per project::

    [projects]
    acme-web = "ACME website rebuild"
    "acme:mobile" = "ACME mobile app"     # a code with a ":" or a "." is quoted (TOML)

Only the user config is read (``config.USER_ONLY_TABLES``): a project file
(``.alr/config.toml`` in a repository) that holds a ``[projects]`` table is never
read, so a repository cannot rename a project. The issued plan (``alr-plan/0.1``)
carries no name of its own, so the plan gives none.

Every entry is checked as data from outside: a code that is not a project code
(the tag grammar), or a name that is not text, is skipped; a name is shown
``display.clean`` (no control, format or line-separator character survives), its
runs of spaces folded to one, and cut to ``NAME_MAX_CHARS`` characters, marked
``...``. A config that cannot be read gives no names (never a failure). On Python
3.10 (``config.parse_toml_minimal``) a quoted code is read as on 3.11+, but a dotted
code (or one in a literal-string key) is not read: that entry
is skipped and named by its line in ``Config.notes``; the other names are read.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

from .config import USER_ONLY_TABLES, ConfigError, load_toml, user_config_path
from .display import clean
from .plans import valid_project

TABLE = USER_ONLY_TABLES[0]      # "projects"
NAME_MAX_CHARS = 60
NAMES_MAX = 2000                 # entries read; a longer table is read this far
_CUT = "..."
_SPACES = re.compile(r"\s+")


def shown_name(value: Any) -> str | None:
    """``value`` as a name is shown, or None when it is no usable name."""
    if not isinstance(value, str):
        return None
    text = _SPACES.sub(" ", clean(value)).strip()
    if not text:
        return None
    if len(text) > NAME_MAX_CHARS:
        text = text[:NAME_MAX_CHARS - len(_CUT)].rstrip() + _CUT
    return text


def names_from(table: Any) -> dict[str, str]:
    """The usable ``code -> name`` entries of a ``[projects]`` table."""
    if not isinstance(table, Mapping):
        return {}
    out: dict[str, str] = {}
    for n, (code, value) in enumerate(table.items()):
        if n >= NAMES_MAX:
            break
        name = shown_name(value)
        if isinstance(code, str) and valid_project(code) and name is not None:
            out[code] = name
    return out


def load(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The project names of the user config (``$XDG_CONFIG_HOME/openalr/config.toml``)."""
    env = os.environ if env is None else env
    try:
        data = load_toml(user_config_path(env))
    except (ConfigError, OSError, RecursionError):
        return {}
    return names_from(data.get(TABLE)) if isinstance(data, Mapping) else {}


def labelled(code: str, names: Mapping[str, str]) -> str:
    """``code (name)`` when ``code`` has a name, else ``code``; the code cleaned."""
    name = names.get(code)
    return f"{clean(code)} ({name})" if name else clean(code)
