"""Configuration.

TOML files, lowest first:

- user: ``$XDG_CONFIG_HOME/openalr/config.toml`` (default
  ``~/.config/openalr/config.toml``);
- project: ``.alr/config.toml`` in the working directory or an ancestor, the
  walk ending at the nearest directory holding ``.git`` and never entering
  ``$HOME`` (the rc-0.1a rule).

Every key has exactly one scope (``SCOPES``, next to ``DEFAULTS``):

- ``project fact``: a repository's project file may set it;
- ``routing`` (where the records go): never from a repository unless the
  user's own ``[routing]`` table takes that key ``from_project_file``, and
  then only within its limits (``ROUTING_TABLE``, below);
- ``personal`` (the profile, who billed the work, alr's own settings, and
  every key not declared a project fact): never from a repository.

Precedence: session > flag > env (``ALR_*``) > user > project > default.
The developer's own word is last: a project file sits BELOW the user config,
and only for project facts; it never reaches any other key.
``profile`` is the exception on every profile: it comes ONLY from the
provisioned (user) config or the default, never from a flag, ``ALR_*``, a
project config or the session (a lower layer must not downgrade a
managed install). ``tag_checks``, ``work_types``, ``clients`` and ``cost_centers`` are
the same for ``ALR_*`` and flags (``PROVISIONED_ONLY``). A project file may only TIGHTEN
``tag_checks`` (``warn`` to ``refuse``, never back) and only ADD to ``work_types``,
``clients`` and ``cost_centers`` (``ADDITIVE_LISTS``).
``price_book_keys`` (organization price-book keys, ``viewer.orgkeys``) comes
only from the user (or provisioned) config: a project file, under any
``repo_settings`` and with or without a trust record, never adds a key.
A lower layer that tries anything else is ignored and listed in
``Config.refused``, so ``/alr-ctl config`` shows the attempt. On the managed
profile ``transmit`` and ``destination`` come only from the managed
install's provisioned (user) config too, and nothing is set per session.
A project file's ``default_tags`` keep only project-scoped tags
(``project:``, ``task:``, ``client:``, ``cost_center:`` and free tags); any
other tag is refused and listed the same way.
A ``task_class`` string from a file, ``ALR_TASK_CLASS`` or a flag that the
record schema rejects is refused the same way, that key only: the lower
layer's value (or the default) stays in force, every other key and the record
file are unchanged, and the attempt is listed in ``Config.refused``.

TOML is read with stdlib ``tomllib`` on Python 3.11+. On 3.10 (no
``tomllib``, and no runtime dependency allowed) a minimal parser reads the
subset this file uses: ``key = value`` lines whose key is bare or a quoted
basic string, with basic strings (every TOML escape, ``\\uXXXX`` and
``\\UXXXXXXXX`` included, decoded the same in a key and a value) or literal
strings, booleans, integers (decimal, ``0x``, ``0o`` and ``0b``, with
underscores between digits) and one-line arrays of strings, ``#`` comments, and
``[table]`` headers (whose keys are ignored here). A key defined twice is an
error, as in ``tomllib``. A literal-string key and a dotted key are not read:
a ``[projects]`` entry written so (``'acme:mobile' = ...``, ``acme.web = ...``,
``projects.p1 = ...``) is skipped, that entry only, and named by its line in
``Config.notes``; the rest of the file is read.
"""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .display import HIDDEN, clean, refusal_text
from .paths import emit_home_override, home_dir
from .tagmodel import check_tag
from .validate import is_task_class

try:
    import tomllib as _tomllib  # Python 3.11+
except ImportError:  # pragma: no cover - exercised on 3.10 only
    _tomllib = None  # type: ignore[assignment]

PROFILE_PERSONAL = "personal"
PROFILE_MANAGED = "managed"
PROFILES = (PROFILE_PERSONAL, PROFILE_MANAGED)
# Older spellings of a profile, accepted for one release (a deprecation line
# is shown while one is in effect). The ONLY place an old name is written.
PROFILE_ALIASES = {"fabric": "managed"}
# The values of ``tag_checks``: what ``/alr-tag`` does with a value its checks find.
TAG_CHECKS_WARN, TAG_CHECKS_REFUSE = "warn", "refuse"
TAG_CHECKS = (TAG_CHECKS_WARN, TAG_CHECKS_REFUSE)


def canonical_profile(value: Any) -> str:
    """The profile ``value`` names, by its canonical spelling, or ConfigError.

    The one path every profile value enters through (the user config, a
    session's saved state, a copied state). A lower layer's attempt never
    enters: it is listed as typed and refused.
    Exact match only: no case folding, no trimming, no look-alike mapping. A
    value that is not a string, is not a profile or an alias is refused; it
    is never read as the weaker profile."""
    if isinstance(value, str):
        if value in PROFILES:
            return value
        if value in PROFILE_ALIASES:
            return PROFILE_ALIASES[value]
    raise ConfigError(f"profile must be one of {PROFILES}")


def profile_alias(value: Any) -> str | None:
    """``value`` when it is a deprecated spelling of a profile, else None."""
    return value if isinstance(value, str) and value in PROFILE_ALIASES else None


def deprecation_line(alias: str) -> str:
    """The one fixed line shown while the old spelling ``alias`` is in effect.
    ``alias`` is a key of ``PROFILE_ALIASES``, never text from outside."""
    return (f'alr: profile "{alias}" is deprecated; use "{PROFILE_ALIASES[alias]}" '
            "(accepted until the next release)")


# The deprecated spelling a ``load_config`` in this process took from the user
# config, else None: a fact about the process, not about one load, so the
# ``alr`` command writes the line once however many times it loaded the config.
_alias_applied: str | None = None


def alias_applied() -> str | None:
    """The deprecated spelling some load in this process applied, else None."""
    return _alias_applied


def clear_alias_applied() -> None:
    """Forget that an alias was applied (the start of one ``alr`` command)."""
    global _alias_applied
    _alias_applied = None


def _note_alias(alias: str | None) -> None:
    global _alias_applied
    if alias is not None:
        _alias_applied = alias


DEFAULTS: dict[str, Any] = {
    "profile": "personal",
    # The directory of the record file ``records.jsonl``. The default is the
    # OpenALR home (``$ALR_EMIT_HOME``, else ``~/.alr-emit``); ``ALR_EMIT_SINK``
    # (a file) still wins over this key.
    "log_dir": "~/.alr-emit",
    "transmit": False,
    "destination": "",
    "default_tags": [],
    # Reserved-key (SPEC §2.3) names the organization expects on every record,
    # e.g. ["project", "task"]. WARN ONLY: a record missing one is counted and
    # reported by the viewer, never refused or dropped. Config files only.
    "required_tags": [],
    # work_type values the organization uses beside the spec's starter list
    # (``alr_emit.reserved.WORK_TYPE_STARTER``). Every form that adds a tag
    # (``/alr-tag add``, ``/alr-tag move``, a plain ``alr tag``, and ``alr tag --move``)
    # checks a value on neither list as ``tag_checks`` says, as does a plan's import check.
    # Set only in the user (provisioned) config, never by ``ALR_*`` or a flag. On the
    # personal profile a trusted project file may also ADD values to it (never remove
    # one); the managed profile refuses a project file's work_types.
    "work_types": [],
    # client values the organization uses beside the codes of alr-clients.csv
    # (``alr_emit.tag_lists``). A value on neither is checked as ``tag_checks`` says by
    # every form that adds a tag (``/alr-tag add``, ``/alr-tag move``, a plain ``alr tag``,
    # and ``alr tag --move``) and by a plan's import check. Set only in the user (provisioned)
    # config, never by ``ALR_*`` or a flag. On the personal profile a trusted project file
    # may also ADD values to it (never remove one); the managed profile refuses a project
    # file's clients.
    "clients": [],
    # cost_center values beside the codes of alr-cost-centers.csv, by the same rule as
    # clients: checked as ``tag_checks`` says, by every form that adds a tag
    # (``/alr-tag add``, ``/alr-tag move``, a plain ``alr tag``, and ``alr tag --move``)
    # and by a plan's import check; a trusted project file may ADD values on the personal
    # profile; the managed profile refuses a project file's cost_centers.
    "cost_centers": [],
    # What every form that adds a tag does with a value its checks find (an unlisted
    # work_type, client or cost_center, a task outside its project's issued plan):
    # "warn" (the default, on every profile) or "refuse". Set only in the user
    # (provisioned) config, never by ``ALR_*`` or a flag. On the personal
    # profile a trusted project file may TIGHTEN it (warn to refuse, never
    # back); the managed profile refuses a project file's tag_checks.
    "tag_checks": "warn",
    "task_class": "interactive",
    # Who billed the work (SPEC §2.2 provider, §2.4 credential; alr_emit.billing).
    # "" is unset. provider overrides what the adapter detected; the
    # credential is emitted only when a label or an id is set, and an id
    # only because the operator set credential_id: none is ever derived.
    "provider": "",
    "credential_label": "",
    "credential_kind": "",
    "credential_id": "",
    # The project's code: the default project: tag, and the default --project
    # of alr plan, alr ev and alr accept. "" is unset.
    "project": "",
    # The project's plan file (the file alr plan new --from reads and the
    # alr plan interview saves), a path RELATIVE to the repository root that
    # never leaves it. "" is unset.
    "plan_file": "",
    # Whether a repository's project file is read at all: "off" (never),
    # "ask" (only a file the user trusted, by its SHA-256, with alr trust) or
    # "trusted" (every project file's project facts). User config only.
    "repo_settings": "ask",
    # The mode alr creates the record file with: "0600" (the owner only) or
    # "0640" (the owner, and the file's group may read it, e.g. a collector);
    # never world-readable. User (or provisioned) config only. No effect on
    # Windows, whose files have no such mode.
    "record_file_mode": "0600",
    # The user's local rates file (``alr_emit.viewer.local_rates``): rates read
    # over the signed price book. "" is <alr home>/local-rates.json; otherwise
    # an absolute path or ~/... (a relative one is refused). User (or
    # provisioned) config only.
    "local_rates": "",
    # Whether the user declares that a repository's rates (a rates_file the
    # user trusted with alr trust) are what the user pays. User config only.
    "project_rates_paid": False,
    # A repository's rates file, RELATIVE to its root, and the SHA-256 of its
    # bytes. Read only when the user's own alr trust record holds this project
    # file (then in either repo_settings mode); a blanket repo_settings =
    # "trusted" alone never applies them. Project file only.
    "rates_file": "",
    "rates_sha256": "",
    # Organization price-book keys trusted beside the built-in key
    # (alr_emit.viewer.orgkeys): "NAME:KEY" strings, KEY the raw 32-byte
    # Ed25519 public key in standard padded base64. At most one fits beside
    # the built-in key. User (or provisioned) config only; never a repository.
    "price_book_keys": [],
}
KEYS = tuple(DEFAULTS)
PRICE_BOOK_KEYS = "price_book_keys"
PRICE_BOOK_KEYS_RULE = ('a one-line list of "NAME:KEY" strings; no organization key is '
                        "trusted")
RECORD_FILE_MODES = {"0600": 0o600, "0640": 0o640}
REPO_SETTINGS_OFF, REPO_SETTINGS_ASK, REPO_SETTINGS_TRUSTED = "off", "ask", "trusted"
REPO_SETTINGS = (REPO_SETTINGS_OFF, REPO_SETTINGS_ASK, REPO_SETTINGS_TRUSTED)
# The user-config table of trusted project files (``alr trust``): one entry
# per file, ``t_<16 hex of the path's SHA-256> = ['<path>', '<sha256>',
# '<trusted_at>']``, a flat key and a one-line array of literal strings, which
# the stdlib-free reader and tomllib read the same way.
TRUST_TABLE = "trusted_projects"

# The scope of every key: who may set it. ONE table, so a new key cannot be
# added without choosing; a key missing from it is personal (scope_of).
SCOPE_PROJECT_FACT = "project fact"   # a trusted repository may set it
SCOPE_ROUTING = "routing"             # where the records go: from a repository only by [routing]
SCOPE_PERSONAL = "personal"           # never from a repository
SCOPE_NAMES = (SCOPE_PROJECT_FACT, SCOPE_ROUTING, SCOPE_PERSONAL)
SCOPES: dict[str, str] = {
    "profile": SCOPE_PERSONAL,
    "log_dir": SCOPE_ROUTING,
    "transmit": SCOPE_ROUTING,
    "destination": SCOPE_ROUTING,
    "default_tags": SCOPE_PROJECT_FACT,     # project-scoped tags only
    "required_tags": SCOPE_PROJECT_FACT,
    "work_types": SCOPE_PROJECT_FACT,       # a repository only adds
    "clients": SCOPE_PROJECT_FACT,          # a repository only adds
    "cost_centers": SCOPE_PROJECT_FACT,     # a repository only adds
    "tag_checks": SCOPE_PROJECT_FACT,       # a repository only tightens
    "task_class": SCOPE_PROJECT_FACT,
    "provider": SCOPE_PERSONAL,
    "credential_label": SCOPE_PERSONAL,
    "credential_kind": SCOPE_PERSONAL,
    "credential_id": SCOPE_PERSONAL,
    "project": SCOPE_PROJECT_FACT,
    "plan_file": SCOPE_PROJECT_FACT,
    "repo_settings": SCOPE_PERSONAL,
    "record_file_mode": SCOPE_PERSONAL,
    "local_rates": SCOPE_PERSONAL,
    "project_rates_paid": SCOPE_PERSONAL,
    "rates_file": SCOPE_PROJECT_FACT,       # only with the user's own trust record
    "rates_sha256": SCOPE_PROJECT_FACT,     # only with the user's own trust record
    "price_book_keys": SCOPE_PERSONAL,      # a repository can never add a key
}
# The project facts that name a repository's rates: read only when the user's
# own alr trust record holds the project file (then in either repo_settings
# mode; a blanket repo_settings = "trusted" alone never applies them), and
# never from the user's config or ALR_*.
REPO_RATE_KEYS = ("rates_file", "rates_sha256")
REPO_RATES_NEED_RECORD = ("a repository's rates apply only when your own alr trust record "
                          "holds this file; a blanket repo_settings = \"trusted\" alone never "
                          "applies them")
REPO_RATES_ONLY = "set only in a repository's project file"


def scope_of(key: str) -> str:
    """The scope of ``key``; a key the table does not name is personal."""
    return SCOPES.get(key, SCOPE_PERSONAL)


PROJECT_FACTS = tuple(k for k in KEYS if scope_of(k) == SCOPE_PROJECT_FACT)
# Keys a project file never sets: every key that is not a project fact. Where
# the records go and who billed them belong to the person running alr, not to
# a repository they cloned. A project value is ignored and listed in
# ``Config.refused``; every other layer is as before.
NEVER_FROM_PROJECT = tuple(k for k in KEYS if k not in PROJECT_FACTS)
# The tag keys a project file's default_tags may carry (and free tags, which
# have no key): the project's own facts, never a credential, identity or
# attribution tag.
PROJECT_TAG_KEYS = ("project", "task", "client", "cost_center")
# Keys only the provisioned (user) config sets on every profile, never ALR_*
# or a flag. tag_checks and work_types are the organization's checks on
# /alr-tag (a project file may only tighten or add, above).
# The value lists a repository's project file may only add to, never remove from.
ADDITIVE_LISTS = ("work_types", "clients", "cost_centers")
PROVISIONED_ONLY = ("profile", "tag_checks", *ADDITIVE_LISTS, "repo_settings",
                    "record_file_mode", "local_rates", "project_rates_paid", *REPO_RATE_KEYS, PRICE_BOOK_KEYS)
# The provisioned-only keys whose ALR_<KEY> spelling names something else: the
# client and cost-center list FILES (alr_emit.tag_lists), so it is never read as an
# attempt at the key.
LIST_FILE_NAMED = ("clients", "cost_centers")
# default_tags has no ALR_* key: the env tag layer is ALR_TAGS (alr_emit.tags);
# the provisioned-only keys have none either.
ENV_KEYS = {k: f"ALR_{k.upper()}" for k in KEYS
            if k not in ("default_tags", "required_tags") and k not in PROVISIONED_ONLY}
# Tables only the user config holds, read by their own readers, never a key above:
# ``[projects]`` maps a project code to the name shown for it (``project_names``). A
# project file's table of that name is never read: a repository cannot rename projects
# (``PROJECT_TABLE_NOTE`` in ``Config.notes`` says it was ignored, once).
USER_ONLY_TABLES = ("projects",)
# The note for a [projects] entry the Python 3.10 reader skipped, naming its line.
SKIPPED_PROJECT_NOTE = ("ignored: user config line {line}: a dotted or literal-string "
                        "[projects] code is not read on Python 3.10")
# The one note for a project file that holds a [projects] table.
PROJECT_TABLE_NOTE = "ignored: [projects] is read from user config only"
SESSION_SETTABLE = ("transmit", "destination", "task_class")
MANAGED_PROVISIONED_ONLY = ("transmit", "destination")
# The /alr-tag checks a repository may tighten or add to, except on the
# managed profile, whose provisioned config always wins over a repository.
MANAGED_CHECKS = ("tag_checks", *ADDITIVE_LISTS)
MANAGED_CHECKS_WIN = "the managed profile's provisioned config decides this"
SOURCES = ("default", "user", "project", "env", "flag", "session")
RECORD_FILE = "records.jsonl"
# The record file itself (a path), above log_dir and every config layer.
ENV_SINK_FILE = "ALR_EMIT_SINK"  # earlier releases' record-file variable (alr_emit.sink)


class ConfigError(ValueError):
    """A config value or file that cannot be used. ``path`` is the config
    file it came from, when one is known (a note can name the file without
    quoting the message, which may quote a configured value)."""

    def __init__(self, message: str, path: Path | None = None) -> None:
        super().__init__(message)
        self.path = path


class ProjectOutsideError(ConfigError):
    """The project file, every link followed, is not inside its repository."""


# ----------------------------------------------------------- TOML reading

# A key is bare, or a quoted basic string (decoded as a basic-string value is).
_KV = re.compile(r'\s*([A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*")\s*=\s*(.+?)\s*$')
# A key the minimal reader does not read: a literal string, or dotted (its parts bare
# or quoted).
_KEY_PART = r"""(?:"(?:[^"\\]|\\.)*"|'[^']*'|[A-Za-z0-9_-]+)"""
_OTHER_KEY = re.compile(rf"\s*({_KEY_PART}(?:\s*\.\s*{_KEY_PART})*)\s*=\s*(.+?)\s*$")
_PROJECTS_TABLE = "projects"     # USER_ONLY_TABLES[0], read by alr_emit.project_names
_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
# Every backslash and what follows it: a valid escape, else the last group
# (an unknown or short escape, which is refused as tomllib refuses it).
_ESCAPE = re.compile(r'\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|["\\bfnrt]|.?)', re.S)
# The control characters TOML allows nowhere in a line (tab is allowed).
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def _unescape(match: re.Match[str]) -> str:
    code = match.group(1)
    if not code or (len(code) == 1 and code not in _ESCAPES):
        raise ConfigError("an escape TOML does not define (or one cut short)")
    if code[0] in "uU":
        point = int(code[1:], 16)
        if point > 0x10FFFF or 0xD800 <= point <= 0xDFFF:
            raise ConfigError("an escape that is not a Unicode scalar value")
        return chr(point)
    return _ESCAPES[code]


def _basic_string(body: str) -> str:
    """The text of a basic string (between its quotes), its escapes decoded:
    the one decoder of a basic-string value and of a quoted key."""
    return _ESCAPE.sub(_unescape, body)


def _projects_entry(target_name: str | None, key: str) -> bool:
    """Whether a key the reader does not read (a literal string, or dotted) names a
    ``[projects]`` entry: a key in the ``[projects]`` table, or a top-level
    ``projects.<code>``."""
    if target_name == _PROJECTS_TABLE:
        return True
    if target_name is None:
        head = re.match(_KEY_PART, key)
        return head is not None and head.group(0).strip("\"'") == _PROJECTS_TABLE \
            and key[head.end():].lstrip().startswith(".")
    return False


def _strip_comment(text: str) -> str:
    out, quote = [], None
    for ch in text:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


# TOML's integer spellings, ASCII digits only (int() takes any digit): decimal
# (an underscore only between digits), and unsigned 0x, 0o and 0b forms.
_INTEGERS = (
    # No leading zero (``0640``, ``00``), as tomllib refuses them.
    (re.compile(r"[+-]?(?:0|[1-9][0-9]*(?:_[0-9]+)*)"), 10, 0),
    (re.compile(r"0x[0-9A-Fa-f]+(?:_[0-9A-Fa-f]+)*"), 16, 2),
    (re.compile(r"0o[0-7]+(?:_[0-7]+)*"), 8, 2),
    (re.compile(r"0b[01]+(?:_[01]+)*"), 2, 2),
)


def _scalar(raw: str) -> Any:
    if raw in ("true", "false"):
        return raw == "true"
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return _basic_string(raw[1:-1])
    for pattern, base, prefix in _INTEGERS:
        if pattern.fullmatch(raw):
            return int(raw[prefix:].replace("_", ""), base)
    raise ConfigError(f"unsupported TOML value {raw!r}")


def parse_toml_minimal(text: str, skipped: list[int] | None = None) -> dict[str, Any]:
    """The stdlib-free TOML subset used on Python 3.10 (see module doc).
    A dotted or literal-string ``[projects]`` code is skipped, that entry only, and its
    line number appended to ``skipped`` (when given) once the whole file has parsed: a
    file that does not parse skips nothing, as ``tomllib`` reads nothing of it."""
    skipped_here: list[int] = []
    top: dict[str, Any] = {}
    target = top
    target_name: str | None = None
    # Lines end at a newline (an optional carriage return before it), as in
    # tomllib; any other control character, in a string, a key, a value or a
    # comment, is refused as tomllib refuses it. A carriage return is stripped only
    # where a newline follows it: the last segment, which no newline ends, keeps a
    # final one, and it is refused as tomllib refuses it.
    lines = text.split("\n")
    for n, line in enumerate(lines, 1):
        if n < len(lines) and line.endswith("\r"):
            line = line[:-1]
        if _CONTROL.search(line):
            raise ConfigError(f"line {n}: a control character")
        body = _strip_comment(line)
        if not body:
            continue
        if body.startswith("["):
            name = body.strip("[]").strip()
            if name in top:          # as tomllib: a table is defined once
                raise ConfigError(f"line {n}: table defined twice")
            target = top.setdefault(name, {})
            target_name = name
            continue
        m = _KV.fullmatch(body)
        if not m:
            other = _OTHER_KEY.fullmatch(body)
            if other and _projects_entry(target_name, other.group(1)):
                skipped_here.append(n)
                continue
            raise ConfigError(f"line {n}: not 'key = value'")
        key, raw = m.groups()
        if key.startswith('"'):
            key = _basic_string(key[1:-1])
        if key in target:     # as tomllib: a key defined twice (bare or quoted) is an error
            raise ConfigError(f"line {n}: a key defined twice")
        if raw.startswith("["):
            if not raw.endswith("]"):
                raise ConfigError(f"line {n}: arrays must fit on one line")
            inner = raw[1:-1].strip().rstrip(",")
            items = re.findall(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'|[^,\s]+', inner)
            target[key] = [_scalar(i) for i in items]
        else:
            target[key] = _scalar(raw)
    if skipped is not None:
        skipped.extend(skipped_here)
    return top


def load_toml(path: Path, skipped: list[int] | None = None) -> dict[str, Any]:
    """A TOML file as a dict ({} if missing). Raises ConfigError if unreadable.
    ``skipped`` collects the lines the minimal reader skipped (Python 3.10)."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(f"{path}: {exc}", path) from exc
    return parse_toml_bytes(data, path, skipped)


def parse_toml_bytes(data: bytes, path: Path,
                     skipped: list[int] | None = None) -> dict[str, Any]:
    """``data`` (the bytes of the file at ``path``) as TOML, or ConfigError.
    ``skipped`` collects the lines the minimal reader skipped (Python 3.10).
    A file that does not parse and gives ``record_file_mode`` an unquoted value
    (``0640``, ``640.0``) says the two values, written in quotes, on every Python."""
    text: str | None = None
    try:
        # Inside the try: a file that is not UTF-8 is unreadable exactly as a
        # file that is not TOML is (a ConfigError), never an uncaught error.
        text = data.decode("utf-8-sig")
        if _tomllib is not None:
            return _tomllib.loads(text)
        return parse_toml_minimal(text, skipped)
    except (ValueError, ConfigError, RecursionError) as exc:
        hint = (f" ({RECORD_FILE_MODE_HINT})"
                if text is not None and _UNQUOTED_MODE.search(text) else "")
        raise ConfigError(f"{path}: {exc}{hint}", path) from exc


# A record_file_mode line whose value is not a quoted string, and what an
# unreadable file holding one is told.
_UNQUOTED_MODE = re.compile(r"""^[ \t]*record_file_mode[ \t]*=[ \t]*[^"' \t\r\n]""", re.M)
RECORD_FILE_MODE_HINT = ('record_file_mode must be "0600" or "0640", written in quotes; '
                         "a record file is never world-readable")


# ----------------------------------------------------------- locations

def _home(env: Mapping[str, str]) -> Path:
    return home_dir(env)


def user_config_path(env: Mapping[str, str]) -> Path:
    base = env.get("XDG_CONFIG_HOME")
    root = Path(base) if base else _home(env) / ".config"
    return root / "openalr" / "config.toml"


def project_config_path(cwd: str | os.PathLike[str] | None,
                        env: Mapping[str, str]) -> Path | None:
    """The nearest ``.alr/config.toml`` from ``cwd`` up to the nearest
    ``.git`` directory, never entering ``$HOME`` (unless cwd IS ``$HOME``)."""
    if not cwd:
        return None
    try:
        start = Path(cwd).resolve()
        home = _home(env).resolve()
    except OSError:
        return None
    for d in (start, *start.parents):
        if d == home and d != start:
            return None
        cand = d / ".alr" / "config.toml"
        if cand.is_file():
            return cand
        if (d / ".git").exists():
            return None
    return None


def repository_root(cwd: str | os.PathLike[str] | None,
                    env: Mapping[str, str]) -> Path | None:
    """The directory the project walk stops at (``project_config_path``'s
    rules): the one holding ``.alr/config.toml`` or ``.git``, else None. A
    ``plan_file`` is relative to it."""
    if not cwd:
        return None
    try:
        start = Path(cwd).resolve()
        home = _home(env).resolve()
    except OSError:
        return None
    for d in (start, *start.parents):
        if d == home and d != start:
            return None
        if (d / ".alr" / "config.toml").is_file() or (d / ".git").exists():
            return d
    return None


# ----------------------------------------------------------- resolution

def _coerce(key: str, value: Any, source: str) -> Any:
    want = type(DEFAULTS[key])
    if key in ("default_tags", "required_tags", *ADDITIVE_LISTS):
        if isinstance(value, str):
            value = [t for t in re.split(r"[,\s]+", value) if t]
        if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
            raise ConfigError(f"{key} from {source} must be a list of strings")
        if key == "required_tags":   # "project:" and "project" both name the key
            # Each key once, first-seen order: every reader (alr check, the dashboard)
            # sees one entry per key, so a repeat never counts a record twice.
            value = list(dict.fromkeys(t.rstrip(":") for t in value if t.rstrip(":")))
        return value
    if key == PRICE_BOOK_KEYS:
        # The shape only; each entry is checked by alr_emit.viewer.orgkeys.
        if not string_list(value):
            raise ConfigError(f'{key} from {source} must be a list of "NAME:KEY" strings')
        return list(value)
    if want is bool:
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True
            if low in ("0", "false", "no", "off"):
                return False
        if not isinstance(value, bool):
            raise ConfigError(f"{key} from {source} must be true or false")
        return value
    if key == "record_file_mode" and (not isinstance(value, str)
                                      or value not in RECORD_FILE_MODES):
        # A number (640, 0o640) is refused naming the two values, as a string is.
        raise ConfigError(f"record_file_mode from {source} must be \"0600\" or \"0640\" "
                          "(a quoted string; a record file is never world-readable)")
    if not isinstance(value, str):
        raise ConfigError(f"{key} from {source} must be a string")
    if key == "profile":
        try:
            return canonical_profile(value)
        except ConfigError:
            raise ConfigError(f"profile from {source} must be one of {PROFILES}") from None
    if key == "tag_checks" and value not in TAG_CHECKS:
        raise ConfigError(f"tag_checks from {source} must be one of {TAG_CHECKS}")
    if key == "repo_settings" and value not in REPO_SETTINGS:
        raise ConfigError(f"repo_settings from {source} must be one of {REPO_SETTINGS}")
    if key == "task_class" and not is_task_class(value):
        # Refused where it is set: a value the record schema rejects would make
        # every record stamped with it invalid. The value is never quoted back.
        raise ConfigError(f"task_class from {source} must match the record schema's pattern "
                          "(lowercase letters, digits and . _ : -, 1 to 64 characters, "
                          "starting with a letter or digit)")
    if key == "project" and not valid_project_code(value):
        raise ConfigError(f"project from {source} must be a project code (it becomes "
                          "the project: tag)")
    if key == "plan_file" and plan_file_problem(value):
        raise ConfigError(f"plan_file from {source} must be a path relative to the "
                          "repository root that stays inside it")
    if key == "rates_file" and plan_file_problem(value):
        raise ConfigError(f"rates_file from {source} must be a path relative to the "
                          "repository root that stays inside it")
    if key == "rates_sha256" and value and not _SHA256.fullmatch(value):
        raise ConfigError(f"rates_sha256 from {source} must be 64 lowercase hex digits")
    if key == "local_rates" and local_rates_problem(value):
        raise ConfigError(f"local_rates from {source} {local_rates_problem(value)}")
    return value


def string_list(value: Any) -> bool:
    """``value`` is a list of strings (a TOML one-line array of strings)."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


LOCAL_RATES_RULE = ("an absolute path, or one that starts with ~/ (your HOME), never "
                    "relative to the directory alr runs in")


def home_relative(value: str) -> bool:
    """``value`` starts with ``~/`` (or is ``~``): a path under the user's HOME."""
    return value == "~" or value.startswith("~/") or (os.sep != "/"
                                                      and value.startswith("~" + os.sep))


def local_rates_problem(value: Any) -> str | None:
    """Why ``value`` cannot be the user's ``local_rates``, else None ("" is the
    default). A relative path is refused: it would be read from the directory
    ``alr`` runs in, where a repository could plant it."""
    if not isinstance(value, str) or value == "":
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "must be a path with no control character"
    if home_relative(value) or Path(value).is_absolute():
        return None
    return "must be " + LOCAL_RATES_RULE


def valid_project_code(value: Any) -> bool:
    """``value`` is "" (unset) or a code that makes a valid ``project:`` tag."""
    if value == "":
        return True
    from .tagmodel import check_tag

    return isinstance(value, str) and check_tag(f"project:{value}") is None


def plan_file_problem(value: Any) -> str | None:
    """Why ``value`` cannot be a ``plan_file`` (it must be relative to the
    repository root and never leave it), else None. "" (unset) is fine. Read
    as a path on every OS, so a Windows form is refused on POSIX too."""
    if value == "":
        return None
    if not isinstance(value, str):
        return "not a string"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return "a control character"
    if (value.startswith(("/", "\\", "~")) or PureWindowsPath(value).drive
            or PurePosixPath(value).is_absolute()):
        return "an absolute path"
    if ".." in re.split(r"[/\\]+", value):
        return "a path through .."
    return None


def inside(path: Path, root: Path) -> bool:
    """``path``, every link in it followed, is ``root`` or under it (fails closed)."""
    try:
        real, base = path.resolve(), root.resolve()
    except (OSError, RuntimeError):
        return False
    return real == base or base in real.parents


@dataclass
class Config:
    """The resolved configuration: ``values[key]`` and ``sources[key]``,
    plus each file layer's ``default_tags`` for the tag model."""

    values: dict[str, Any]
    sources: dict[str, str]
    user_tags: list[str] = field(default_factory=list)
    project_tags: list[str] = field(default_factory=list)
    # The 1-based entries of an applied project file's default_tags that a repository may
    # not set (``project_default_tags``): dropped, and named by number in one stderr note.
    project_tags_refused: list[int] = field(default_factory=list)
    project_tags_invalid: list[int] = field(default_factory=list)
    user_path: Path | None = None
    project_path: Path | None = None
    # (key, attempted value as typed, source) a lower layer tried to set and was
    # refused; a reply lists the value through ``attempt_text``.
    refused: list[tuple[str, Any, str]] = field(default_factory=list)
    # The deprecated spelling the user config used for ``profile`` (a key of
    # ``PROFILE_ALIASES``), else None. ``values["profile"]`` is always canonical.
    profile_alias: str | None = None
    # The repository root the project walk found (``repository_root``), else None.
    repo_root: Path | None = None
    # The project file's trust state (``TRUST_*``), the SHA-256 of its bytes,
    # the file as parsed when it was NOT applied (shown, never used), and why
    # it could not be read (a repository file never fails the load).
    project_trust: str = "none"
    project_sha256: str | None = None
    project_pending: dict[str, Any] | None = None
    project_error: Any = None
    # The trust record's SHA-256 when the file changed since it was trusted.
    trusted_sha256: str | None = None
    # (source, note): alr's own words about a config entry that was not read
    # (never a configured value); ``/alr-ctl config`` and ``alr check`` list them.
    notes: list[tuple[str, str]] = field(default_factory=list)
    # The user's [routing] mode of each routing key (``ROUTE_*``), the user
    # rule that let a project value in (key -> text), and every routing
    # attempt refused, with its reason: (name, value as typed, source, reason).
    routing_modes: dict[str, str] = field(default_factory=dict)
    routing_allowed: dict[str, str] = field(default_factory=dict)
    routing_refused: list[tuple[str, Any, str, str]] = field(default_factory=list)

    @property
    def profile(self) -> str:
        return self.values["profile"]

    def plan_file_path(self) -> Path | None:
        """The configured ``plan_file`` under the repository root, or None when
        it is unset, there is no repository root, or it would leave the root
        (an absolute path, ``..``, or a link out of it: never followed out)."""
        raw = self.values.get("plan_file") or ""
        if not raw or self.repo_root is None or plan_file_problem(raw):
            return None
        path = self.repo_root / raw
        return path if inside(path, self.repo_root) else None

    def with_session(self, overrides: Mapping[str, Any], *, profile: str | None = None
                     ) -> Config:
        """This config with the session's overrides (and its fixed profile).
        A ``profile`` is canonicalized here too (an unusable one raises)."""
        values, sources = dict(self.values), dict(self.sources)
        routing_refused = list(self.routing_refused)
        if profile is not None:
            values["profile"] = canonical_profile(profile)
        if values["profile"] != PROFILE_MANAGED:
            for key, value in overrides.items():
                if key in SESSION_SETTABLE:
                    if self.routing_modes.get(key) == ROUTE_DISABLE:
                        # Disabled in the user's [routing] table: no layer sets it.
                        routing_refused.append((key, value, "session", ROUTE_DISABLED_WHY))
                        continue
                    values[key], sources[key] = value, "session"
        return replace(self, values=values, sources=sources, refused=list(self.refused),
                       notes=list(self.notes), routing_refused=routing_refused)


REPO_MAY_NOT = "a repository may not set this; set it in your own config"


def source_label(cfg: Config, source: str) -> str:
    """``source`` as ``alr check`` and ``/alr-ctl config`` show it: the
    project layer is named ``repo`` with its trust state."""
    repo = f"repo ({cfg.project_trust})"
    return " + ".join(repo if part == "project" else part for part in source.split("+"))


def project_refusal_line(cfg: Config) -> str | None:
    """The one line naming every key a project file tried and was refused,
    or None. Its keys are named, never its values (cleaned by the caller)."""
    keys = list(dict.fromkeys(k for k, _v, src in cfg.refused if src == "project"))
    if not keys or cfg.project_path is None:
        return None
    return (f"project config {cfg.project_path}: refused {name_list(keys)} "
            "(a repository may not set these); see Configuration in the alr-emit manual, "
            "https://github.com/openalr/alr-emit/blob/main/MANUAL.md#configuration")


REFUSED_KEYS_SHOWN = 24


def name_list(names: Any) -> str:
    """Names from outside alr (a repository's keys) as one bounded list: at
    most ``REFUSED_KEYS_SHOWN`` of them, each cut to ``ATTEMPT_MAX_CHARS``
    characters, then "and N more", so a flood of names cannot fill a reply
    or a terminal. Not cleaned: the caller cleans the line it builds."""
    names = [str(n) for n in names]
    shown = ", ".join(n[:ATTEMPT_MAX_CHARS] for n in names[:REFUSED_KEYS_SHOWN])
    if len(names) > REFUSED_KEYS_SHOWN:
        shown += f" and {len(names) - REFUSED_KEYS_SHOWN} more"
    return shown


def refusal_reason(key: str, source: str | None = None, profile: str | None = None) -> str:
    """Why a ``Config.refused`` attempt at ``key`` from ``source`` was not taken
    (``profile``: the profile in force, when known)."""
    if source == "project":
        if key == ROUTING_TABLE:
            return ROUTING_NOT_FROM_REPO
        if key not in PROJECT_FACTS:
            return REPO_MAY_NOT
        if key in MANAGED_CHECKS and profile == PROFILE_MANAGED:
            return MANAGED_CHECKS_WIN
        if key == "default_tags":
            return ("a repository may set only project:, task:, client:, cost_center: "
                    "and free tags")
        if key == "tag_checks":
            return "a repository may only tighten tag_checks (warn to refuse)"
        if key == "required_tags":
            return "a repository may require only project, task, client and cost_center"
        if key in REPO_RATE_KEYS:
            return REPO_RATES_NEED_RECORD
    if key in REPO_RATE_KEYS and source == "user":
        return REPO_RATES_ONLY
    if key == "local_rates" and source == "user":
        return LOCAL_RATES_RULE
    if key == PRICE_BOOK_KEYS and source == "user":
        return PRICE_BOOK_KEYS_RULE
    if key in PROVISIONED_ONLY:
        return "provisioned config only"
    if key == "project":
        return "not a project code (it becomes the project: tag)"
    if key == "plan_file":
        return "a path relative to the repository root that stays inside it"
    return "not the record schema's task_class pattern"


ATTEMPT_MAX_CHARS = 64
ATTEMPT_CUT = "..."


# How deep a refused attempt's arrays and tables are shown; deeper ones are
# shown as ``[...]`` / ``{...}``. The render stops once it holds more than
# ``_ATTEMPT_BUDGET`` characters (enough to know the text must be cut).
ATTEMPT_MAX_DEPTH = 8
_ATTEMPT_BUDGET = ATTEMPT_MAX_CHARS + 1
_INT_MAX_BITS = 256          # a longer integer is named by its size, not spelled
_SCALARS = (bool, float, type(None), datetime.date, datetime.time)
_DONE = object()


def _scalar_text(value: Any) -> str:
    if isinstance(value, (str, bytes)):
        return repr(value[:_ATTEMPT_BUDGET])         # sliced before repr
    if isinstance(value, int) and not isinstance(value, bool):
        bits = value.bit_length()
        return repr(value) if bits <= _INT_MAX_BITS else f"<int of {bits} bits>"
    if isinstance(value, _SCALARS):
        return repr(value)
    return f"<{type(value).__name__}>"


def _render_attempt(value: Any) -> str:
    """``value`` spelled as ``repr`` would spell it, by alr's own rule: no
    ``repr`` of a container and no recursion (an explicit stack), arrays and
    tables shown ``ATTEMPT_MAX_DEPTH`` levels deep, and nothing rendered past
    ``_ATTEMPT_BUDGET`` characters, so the interpreter's limits never decide."""
    out: list[str] = []
    size = 0
    # ["value", v, depth] | ["text", s] |
    # ["items", iterator, is_table, close, first, depth of the items]
    stack: list[list[Any]] = [["value", value, 0]]
    while stack and size <= _ATTEMPT_BUDGET:
        top = stack[-1]
        if top[0] == "items":
            item = next(top[1], _DONE)
            if item is _DONE:
                stack.pop()
                piece = top[3]
            else:
                piece = "" if top[4] else ", "
                top[4] = False
                depth = top[5]
                if top[2]:
                    key, val = item
                    stack += [["value", val, depth], ["text", ": "], ["value", key, depth]]
                else:
                    stack.append(["value", item, depth])
        elif top[0] == "text":
            stack.pop()
            piece = top[1]
        else:
            stack.pop()
            item, depth = top[1], top[2]
            if isinstance(item, (list, tuple, dict)):
                table = isinstance(item, dict)
                opening, close = ("{", "}") if table else (("[", "]") if isinstance(item, list)
                                                           else ("(", ")"))
                if depth >= ATTEMPT_MAX_DEPTH:
                    piece = opening + "..." + close
                else:
                    piece = opening
                    entries = iter(item.items()) if table else iter(item)
                    stack.append(["items", entries, table, close, True, depth + 1])
            else:
                piece = _scalar_text(item)
        out.append(piece)
        size += len(piece)
    return "".join(out)


def attempt_text(value: Any) -> str:
    """A refused attempt as a reply lists it, whatever its type (a string, an
    array, a table, a number): rendered by ``_render_attempt`` (bounded in
    depth and length), cleaned (``display.clean``), then cut to
    ``ATTEMPT_MAX_CHARS`` characters in all, so an oversized or deep attempt
    cannot fill a reply, on any interpreter or stack size."""
    text = clean(_render_attempt(value))
    if len(text) > ATTEMPT_MAX_CHARS:
        text = text[:ATTEMPT_MAX_CHARS - len(ATTEMPT_CUT)] + ATTEMPT_CUT
    return text


# ----------------------------------------------------------- trust

# A project file's trust state, as Config.project_trust holds it.
TRUST_NONE = "none"                       # no project file was found
TRUST_OFF = "off"                         # repo_settings = "off": never read
TRUST_UNTRUSTED = "untrusted"             # ask, and no trust record names it
TRUST_CHANGED = "changed"                 # ask, and its bytes changed since alr trust
TRUST_RECORDED = "trusted"                # ask, and a trust record holds its SHA-256
TRUST_BLANKET = "trusted by repo_settings"  # repo_settings = "trusted"
APPLIED_TRUST = (TRUST_RECORDED, TRUST_BLANKET)
# A project file larger than this is not read (it contributes nothing, and
# alr check says so); a project value longer than PROJECT_VALUE_MAX
# characters as shown is refused, that key only.
PROJECT_FILE_MAX_BYTES = 4 * 1024 * 1024
PROJECT_VALUE_MAX = 4096
_SHA256 = re.compile(r"[0-9a-f]{64}")


def file_sha256(data: bytes) -> str:
    """The SHA-256 of a file's bytes, the one hash a trust record holds."""
    return hashlib.sha256(data).hexdigest()


def trust_key(path: str) -> str:
    """The trust table's key for the project file ``path``: a bare TOML key."""
    return "t_" + hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def trust_records(user: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """``{path: (sha256, trusted_at)}`` from the user config's trust table.
    An entry of any other shape, or whose key is not its path's, is ignored
    (it trusts nothing)."""
    table = user.get(TRUST_TABLE)
    out: dict[str, tuple[str, str]] = {}
    if not isinstance(table, dict):
        return out
    for key, entry in table.items():
        if (isinstance(entry, list) and len(entry) == 3
                and all(isinstance(x, str) for x in entry)
                and _SHA256.fullmatch(entry[1]) and key == trust_key(entry[0])):
            out[entry[0]] = (entry[1], entry[2])
    return out


def read_project_bytes(path: Path) -> bytes:
    """The project file's bytes (at most ``PROJECT_FILE_MAX_BYTES``), or ConfigError."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(PROJECT_FILE_MAX_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"{path}: {exc}", path) from exc
    if len(data) > PROJECT_FILE_MAX_BYTES:
        raise ConfigError(f"{path}: larger than {PROJECT_FILE_MAX_BYTES} bytes", path)
    return data


def repo_settings_of(user: Mapping[str, Any]) -> str:
    """The user config's ``repo_settings``, or ConfigError naming the values."""
    if "repo_settings" not in user:
        return DEFAULTS["repo_settings"]
    return _coerce("repo_settings", user["repo_settings"], "user")


def user_repo_settings(env: Mapping[str, str] | None = None) -> str:
    """``repo_settings`` from the user config alone; "off" (read nothing from
    a repository) when that config cannot be read: fails closed."""
    env = os.environ if env is None else env
    try:
        return repo_settings_of(load_toml(user_config_path(env)))
    except ConfigError:
        return REPO_SETTINGS_OFF


def user_record_file_mode(env: Mapping[str, str] | None = None) -> int:
    """The mode a new record file is created with, from the user config alone
    (``record_file_mode``); 0600 when that config cannot be read or names
    another value: fails closed, never looser."""
    env = os.environ if env is None else env
    try:
        user = load_toml(user_config_path(env))
        if "record_file_mode" not in user:
            return RECORD_FILE_MODES[DEFAULTS["record_file_mode"]]
        return RECORD_FILE_MODES[_coerce("record_file_mode", user["record_file_mode"], "user")]
    except ConfigError:
        return RECORD_FILE_MODES[DEFAULTS["record_file_mode"]]


def _project_layer(proj_path: Path | None, user: Mapping[str, Any], mode: str,
                   skipped: list[int] | None = None
                   ) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(the layer applied, the facts about the file)`` for a project file
    under ``repo_settings`` ``mode``. A file is read only when the mode is not
    off; its bytes are hashed and parsed once; it is applied only when trusted.
    A file that cannot be read never fails the load: it contributes nothing.
    ``skipped`` collects the lines the minimal reader skipped (Python 3.10)."""
    facts: dict[str, Any] = {"project_trust": TRUST_NONE}
    if proj_path is None:
        return {}, facts
    if mode == REPO_SETTINGS_OFF:
        facts["project_trust"] = TRUST_OFF
        return {}, facts
    if not inside(proj_path, proj_path.parent.parent):
        # A linked .alr (or config.toml) that leads out of the repository is
        # never read: a clone must not apply a file from elsewhere on disk.
        facts.update(project_trust=TRUST_UNTRUSTED, project_error=ProjectOutsideError(
            f"{proj_path}: resolves outside the repository", proj_path))
        return {}, facts
    try:
        data = read_project_bytes(proj_path)
    except ConfigError as exc:
        facts.update(project_trust=TRUST_UNTRUSTED, project_error=exc)
        return {}, facts
    sha = file_sha256(data)
    record = trust_records(user).get(str(proj_path))
    if mode == REPO_SETTINGS_TRUSTED:
        state = TRUST_BLANKET
    elif record is not None and record[0] == sha:
        state = TRUST_RECORDED
    else:
        state = TRUST_CHANGED if record is not None else TRUST_UNTRUSTED
    facts.update(project_trust=state, project_sha256=sha,
                 trusted_sha256=record[0] if record is not None else None)
    try:
        parsed = parse_toml_bytes(data, proj_path, skipped)
    except ConfigError as exc:
        facts["project_error"] = exc
        return {}, facts
    if state in APPLIED_TRUST:
        return parsed, facts
    facts["project_pending"] = parsed
    return {}, facts


# ----------------------------------------------------------- routing

# The user's ``[routing]`` table (the user or provisioned config only; a
# repository's table of that name is refused and listed) says, for each
# routing key, where it may come from:
#
# - no entry (the default): the user's own top-level value, else the built-in
#   default; a repository's value is refused, as it always was;
# - "disable": no layer sets it (transmit off, destination empty, log_dir the
#   default); any value for it, a repository's included, is refused and listed;
# - any other value: the user's own value, an ordinary user setting (it wins
#   over the user's top-level key); a repository's value is refused and listed;
# - "from_project_file": a project file's value is used, only from a file the
#   user's own alr trust record holds by its SHA-256 (in either mode; a blanket
#   repo_settings = "trusted" alone never) and only within ``allow_destinations`` and
#   ``allow_log_dirs``; anything else is refused and listed, and the user's
#   own value (or the default) stays in force.
ROUTING_TABLE = "routing"
ROUTING_KEYS = tuple(k for k in KEYS if scope_of(k) == SCOPE_ROUTING)
ROUTING_ALLOW = ("allow_destinations", "allow_log_dirs")
ROUTING_NAMES = (*ROUTING_KEYS, *ROUTING_ALLOW)
ROUTE_DEFAULT = "default"
ROUTE_OWN = "own"
ROUTE_DISABLE = "disable"
ROUTE_FROM_PROJECT = "from_project_file"
# Why a routing attempt was refused, as alr check and /alr-ctl config list it.
ROUTE_DISABLED_WHY = "your [routing] table disables it, so no layer sets it"
ROUTE_OWN_WHY = "your [routing] table gives it your own value"
ROUTING_NOT_FROM_REPO = "a repository may never set [routing]; only your own config holds it"
ROUTING_UNKNOWN_NAME = ("[routing] names only log_dir, transmit, destination, "
                        "allow_destinations and allow_log_dirs")
ROUTING_NOT_TABLE = "[routing] must be a table"
ROUTE_MISSPELT_MODE = 'not a mode: write "disable" or "from_project_file" exactly'
ROUTE_UNTRUSTED = "the project file is untrusted; a route needs your alr trust record for it"
ROUTE_CHANGED = "the project file changed since alr trust; run alr trust again"
ROUTE_BLANKET = ("a route applies only when your own alr trust record holds this file; "
                 "a blanket repo_settings = \"trusted\" alone never applies it")
ROUTE_DEST_BAD = "not a scheme://host[:port] address alr can match"
ROUTE_DEST_USERINFO = "an address with a user@ part is never matched"
ROUTE_DEST_UNMATCHED = "not matched by your [routing] allow_destinations"
ROUTE_LOG_RELATIVE = "a repository's log_dir must be an absolute path"
ROUTE_LOG_CONTROL = ("a repository's log_dir must hold no control character, format character, "
                     "line separator (U+2028) or paragraph separator (U+2029)")
ROUTE_LOG_INSIDE = ("it resolves inside a worktree of this repository, where git add "
                    "would pick the records up")
ROUTE_LOG_UNCHECKED = "this repository's worktrees cannot be listed, so it is not checked"
ROUTE_LOG_UNMATCHED = "not matched by your [routing] allow_log_dirs"
ROUTE_TRANSMIT_ALONE = ("transmit turns on only with an allowed destination from the same "
                        "file or your own")
ROUTE_BAD_PATTERN = "not a pattern alr can match"
ROUTE_TOO_LARGE = "too large"
_MODE_LOOKALIKES = {"disable", "disabled", "from_project_file", "from_project",
                    "from_project_files", "project", "project_file", "from_repo"}
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PORT = re.compile(r"[1-9][0-9]{0,4}")
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_IPV4 = re.compile(rf"{_OCTET}(?:\.{_OCTET}){{3}}")
_IPV6 = re.compile(r"\[[0-9a-f:.]+\]")
# A ``*`` label of an allow_destinations pattern: one or more host labels.
_LABELS = r"[a-z0-9-]+(?:\.[a-z0-9-]+)*"
_GIT_FILE_MAX = 4096


def _misspelt_mode(value: Any) -> bool:
    """``value`` reads as a routing mode written another way ("Disable",
    "from-project-file"): refused, never taken as the user's own value."""
    if not isinstance(value, str) or value in (ROUTE_DISABLE, ROUTE_FROM_PROJECT):
        return False
    return value.strip().lower().replace("-", "_").replace(" ", "_") in _MODE_LOOKALIKES


def split_address(text: Any, *, pattern: bool = False
                  ) -> tuple[str, str, Any, int | None, str] | str:
    """``(scheme, kind, host, port, path)`` of a destination (or, with
    ``pattern``, an ``allow_destinations`` pattern), else why it cannot be
    matched. ASCII only, no whitespace, no user@ part, no query or fragment.
    The scheme and host are compared in lower case. ``kind`` is "ip" (an
    IPv4 dotted quad or a bracketed IPv6 literal, ``host`` its text) or "dns"
    (``host`` a tuple of labels, none empty, so a trailing dot is refused; a
    pattern's label may be ``*``)."""
    if not isinstance(text, str) or not text or len(text) > PROJECT_VALUE_MAX:
        return ROUTE_DEST_BAD
    if any(not 32 < ord(ch) < 127 for ch in text):
        return ROUTE_DEST_BAD
    scheme, sep, rest = text.partition("://")
    scheme = scheme.lower()
    if not sep or not _SCHEME.fullmatch(scheme) or "?" in rest or "#" in rest:
        return ROUTE_DEST_BAD
    authority, slash, path = rest.partition("/")
    path = slash + path
    if "@" in authority:
        return ROUTE_DEST_USERINFO
    if authority.startswith("["):
        host, close, tail = authority.partition("]")
        host = (host + close).lower()
        if not close or not _IPV6.fullmatch(host) or (tail and not tail.startswith(":")):
            return ROUTE_DEST_BAD
        port_text: str | None = tail[1:] if tail else None
        kind, name = "ip", host
    else:
        host, colon, port = authority.partition(":")
        host = host.lower()
        port_text = port if colon else None
        if _IPV4.fullmatch(host):
            kind, name = "ip", host
        else:
            labels = tuple(host.split("."))
            for label in labels:
                if not (_LABEL.fullmatch(label) or (pattern and label == "*")):
                    return ROUTE_DEST_BAD
            # A DNS name ends in a label that starts with a letter (or a
            # pattern's ``*``): a numeric form that is not a dotted quad
            # (``0x7f.1``, ``10.1``) is never read as a name.
            if not (labels[-1] == "*" or labels[-1][0].isalpha()):
                return ROUTE_DEST_BAD
            kind, name = "dns", labels
    port_number: int | None = None
    if port_text is not None:
        if not _PORT.fullmatch(port_text) or int(port_text) > 65535:
            return ROUTE_DEST_BAD
        port_number = int(port_text)
    return scheme, kind, name, port_number, path


def destination_matches(dest: tuple[str, str, Any, int | None, str],
                        pat: tuple[str, str, Any, int | None, str]) -> bool:
    """``dest`` (``split_address``) matches the pattern ``pat``: the same
    scheme, port (none matches only none) and path, and the same host, where
    a pattern's ``*`` label stands for one or more DNS labels (never part of
    a label, and never an IP literal: an IP matches only itself)."""
    if dest[0] != pat[0] or dest[3] != pat[3] or dest[4] != pat[4] or dest[1] != pat[1]:
        return False
    if dest[1] == "ip":
        return dest[2] == pat[2]
    rx = r"\.".join(_LABELS if label == "*" else re.escape(label) for label in pat[2])
    return re.fullmatch(rx, ".".join(dest[2])) is not None


def _no_control(text: str) -> bool:
    """No character ``clean`` would hide (C0, DEL, C1, the format characters
    the bidi controls among them, the line and paragraph separators), so
    every display shows the path as it is."""
    return not any(unicodedata.category(ch) in HIDDEN for ch in text)


def dir_pattern(text: Any) -> tuple[Path, tuple[str, ...]] | None:
    """An ``allow_log_dirs`` pattern as (its leading part before any ``*``,
    every link in it followed; the rest of its parts), else None. It must be
    absolute, with no ``.`` or ``..`` part and no control character."""
    if (not isinstance(text, str) or not text or len(text) > PROJECT_VALUE_MAX
            or not _no_control(text) or not Path(text).is_absolute()):
        return None
    parts = Path(text).parts
    if any(p in (".", "..") for p in parts):
        return None
    cut = next((i for i, p in enumerate(parts) if "*" in p), len(parts))
    try:
        head = Path(*parts[:cut]).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return head, tuple(parts[cut:])


def dir_matches(real: Path, pat: tuple[Path, tuple[str, ...]]) -> bool:
    """The resolved directory ``real`` matches ``pat`` (``dir_pattern``):
    part for part, the same number of parts; ``*`` in a part matches any run
    of characters inside that one part (never a separator)."""
    head, rest = pat
    parts, lead = real.parts, head.parts
    if len(parts) != len(lead) + len(rest) or parts[:len(lead)] != lead:
        return False
    for part, want in zip(parts[len(lead):], rest):
        rx = "[^/\\\\]*".join(re.escape(piece) for piece in want.split("*"))
        if re.fullmatch(rx, part) is None:
            return False
    return True


def _small_text(path: Path) -> str:
    with open(path, "rb") as fh:
        data = fh.read(_GIT_FILE_MAX + 1)
    if len(data) > _GIT_FILE_MAX:
        raise ValueError("too large")
    return data.decode("utf-8").strip()


def _git_common_dir(top: Path, dotgit: Path) -> Path:
    """The common git directory of the worktree at ``top`` (whose ``.git`` is
    ``dotgit``, a directory or a ``gitdir:`` file), or OSError/ValueError."""
    if dotgit.is_dir():
        return dotgit.resolve()
    text = _small_text(dotgit)
    if not text.startswith("gitdir:"):
        raise ValueError("not a gitdir file")
    gitdir = Path(text[len("gitdir:"):].strip())
    gitdir = (gitdir if gitdir.is_absolute() else top / gitdir).resolve()
    common = gitdir / "commondir"
    if common.is_file():
        named = Path(_small_text(common))
        return (named if named.is_absolute() else gitdir / named).resolve()
    return gitdir


def worktree_roots(root: Path) -> list[Path] | None:
    """Every directory a repository's records must never be written under:
    ``root``, and for it and each ancestor holding ``.git``, that worktree, its
    common git directory, the main worktree and every linked worktree the git
    directory lists. Read from the files git keeps, never by running git.
    None when they cannot be read (the caller fails closed)."""
    try:
        start = root.resolve()
        out = [start]
        for top in (start, *start.parents):
            dotgit = top / ".git"
            if not os.path.lexists(dotgit):
                continue
            common = _git_common_dir(top, dotgit)
            out += [top, common]
            if common.name == ".git":
                out.append(common.parent)
            listed = common / "worktrees"
            if listed.is_dir():
                for entry in sorted(listed.iterdir()):
                    pointer = entry / "gitdir"
                    if not pointer.is_file():
                        continue
                    named = Path(_small_text(pointer))
                    named = named if named.is_absolute() else entry / named
                    out.append(named.parent.resolve())
    except (OSError, RuntimeError, ValueError):
        return None
    return list(dict.fromkeys(out))


def inside_any(real: Path, roots: list[Path]) -> bool:
    """``real`` (a resolved path) is one of ``roots`` or under one, by name or
    by the file system's own identity of each existing directory on its way
    (so a case-folding file system's other spelling is caught). Fails
    closed: an error says inside."""
    try:
        for here in (real, *real.parents):
            for top in roots:
                if here == top:
                    return True
                if os.path.exists(here) and os.path.exists(top) and os.path.samefile(here, top):
                    return True
    except (OSError, ValueError):
        return True
    return False


def _routing_table(user: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, Any],
                                                      dict[str, list[tuple[str, Any]]],
                                                      list[tuple[str, Any, str, str]]]:
    """The user's ``[routing]`` table read: (each routing key's mode, the
    user's own values it gives, the usable allow patterns as (text, parsed),
    every entry refused with its reason)."""
    modes = {k: ROUTE_DEFAULT for k in ROUTING_KEYS}
    own: dict[str, Any] = {}
    allow: dict[str, list[tuple[str, Any]]] = {name: [] for name in ROUTING_ALLOW}
    refused: list[tuple[str, Any, str, str]] = []
    if ROUTING_TABLE not in user:
        return modes, own, allow, refused
    table = user[ROUTING_TABLE]
    if not isinstance(table, dict):
        refused.append((f"[{ROUTING_TABLE}]", table, "user", ROUTING_NOT_TABLE))
        return modes, own, allow, refused
    for name, value in table.items():
        label = f"[{ROUTING_TABLE}] {str(name)[:ATTEMPT_MAX_CHARS]}"
        if name not in ROUTING_NAMES:
            refused.append((label, value, "user", ROUTING_UNKNOWN_NAME))
        elif name in ROUTING_ALLOW:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                refused.append((label, value, "user", "must be a list of strings"))
                continue
            for text in value:
                parsed = (dir_pattern(text) if name == "allow_log_dirs"
                          else split_address(text, pattern=True))
                if parsed is None or isinstance(parsed, str):
                    refused.append((label, text, "user", ROUTE_BAD_PATTERN))
                else:
                    allow[name].append((text, parsed))
        elif value in (ROUTE_DISABLE, ROUTE_FROM_PROJECT) and isinstance(value, str):
            modes[name] = value
        elif _misspelt_mode(value):
            refused.append((label, value, "user", ROUTE_MISSPELT_MODE))
        else:
            try:
                own[name] = _coerce(name, value, "user")
            except ConfigError as exc:
                refused.append((label, value, "user", refusal_text(exc)))
            else:
                modes[name] = ROUTE_OWN
    return modes, own, allow, refused


def _route_problem(key: str, raw: Any, values: Mapping[str, Any],
                   allow: Mapping[str, list[tuple[str, Any]]], root: Path | None
                   ) -> tuple[Any, str] | str:
    """A trusted project file's ``raw`` value for routing key ``key`` under
    ``from_project_file``: (the value, the user rule that allows it), or why
    it is refused."""
    rule = f'your [routing] {key} = "{ROUTE_FROM_PROJECT}"'
    if _larger_than(raw, PROJECT_VALUE_MAX):
        return ROUTE_TOO_LARGE
    try:
        value = _coerce(key, raw, "project")
    except ConfigError as exc:
        return refusal_text(exc)
    if key == "destination":
        if value == "":
            return value, rule
        dest = split_address(value)
        if isinstance(dest, str):
            return dest
        for text, pat in allow["allow_destinations"]:
            if destination_matches(dest, pat):
                return value, f'{rule} and allow_destinations "{text}"'
        return ROUTE_DEST_UNMATCHED
    if key == "log_dir":
        if not _no_control(value):
            return ROUTE_LOG_CONTROL
        if home_relative(value) or not Path(value).is_absolute():
            return ROUTE_LOG_RELATIVE
        roots = worktree_roots(root) if root is not None else None
        try:
            real = Path(value).resolve()
        except (OSError, RuntimeError, ValueError):
            return ROUTE_LOG_UNCHECKED
        if roots is None:
            return ROUTE_LOG_UNCHECKED
        if inside_any(real, roots):
            return ROUTE_LOG_INSIDE
        # The resolved directory is the one checked, so it is the one used:
        # a link the repository could retarget after the check is never
        # followed again.
        for text, pat in allow["allow_log_dirs"]:
            if dir_matches(real, pat):
                return str(real), f'{rule} and allow_log_dirs "{text}"'
        return ROUTE_LOG_UNMATCHED
    # transmit: off always; on only with a destination in force.
    if value is False:
        return value, rule
    if not values.get("destination"):
        return ROUTE_TRANSMIT_ALONE
    return value, rule


ROUTE_SHOWN_MAX = 512


def route_text(value: Any) -> str:
    """A routing value as alr check, /alr-ctl config and alr trust show it:
    a string whole up to ``ROUTE_SHOWN_MAX`` characters (where records would
    go is never cut to a tag's length), cleaned; any other value as
    ``attempt_text`` shows a refused attempt."""
    if not isinstance(value, str):
        return attempt_text(value)
    cut = len(value) > ROUTE_SHOWN_MAX
    return clean(repr(value[:ROUTE_SHOWN_MAX])) + (ATTEMPT_CUT if cut else "")


def routing_source(cfg: Config, key: str) -> str | None:
    """Where a routed value came from and the user rule that let it in, as
    ``alr check`` and ``/alr-ctl config`` show it, or None (not routed)."""
    rule = cfg.routing_allowed.get(key)
    if rule is None or cfg.project_path is None or cfg.sources.get(key) != "project":
        return None
    return (f"from {cfg.project_path} (trusted, sha256 {(cfg.project_sha256 or '')[:16]}); "
            f"allowed by {rule}")


def routing_notice(cfg: Config) -> str | None:
    """The one line the first turn of a session carries when a project file
    routes the records, else None."""
    if cfg.project_path is None:
        return None
    routed = {k for k in cfg.routing_allowed if cfg.sources.get(k) == "project"}
    where = f"per {cfg.project_path}"
    sending = (cfg.values.get("transmit") is True and bool(cfg.values.get("destination"))
               and routed & {"transmit", "destination"})
    if sending and "log_dir" in routed:
        return (f"alr: records go to {cfg.values['destination']} and are written to "
                f"{cfg.values['log_dir']} {where}")
    if sending:
        return f"alr: records go to {cfg.values['destination']} {where}"
    if "log_dir" in routed:
        return f"alr: records are written to {cfg.values['log_dir']} {where}"
    return None


def user_routing_modes(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each routing key's mode from the user config alone (``alr trust``'s
    question); every key at its default when that config cannot be read."""
    env = os.environ if env is None else env
    try:
        return _routing_table(load_toml(user_config_path(env)))[0]
    except ConfigError:
        return {k: ROUTE_DEFAULT for k in ROUTING_KEYS}


def load_config(cwd: str | os.PathLike[str] | None = None,
                env: Mapping[str, str] | None = None,
                flags: Mapping[str, Any] | None = None) -> Config:
    """Resolve every key with its source."""
    env = os.environ if env is None else env
    user_path = user_config_path(env)
    proj_path = project_config_path(cwd, env)
    user_skipped: list[int] = []
    user = load_toml(user_path, user_skipped)
    try:
        mode = repo_settings_of(user)
    except ConfigError as exc:
        exc.path = user_path
        raise
    proj_skipped: list[int] = []
    proj, trust_facts = _project_layer(proj_path, user, mode, proj_skipped)
    # A [projects] entry the minimal reader (Python 3.10) cannot read: that entry only.
    notes = [("user", SKIPPED_PROJECT_NOTE.format(line=n)) for n in user_skipped]
    read = proj or trust_facts.get("project_pending") or {}
    if any(t in read for t in USER_ONLY_TABLES) or proj_skipped:
        # A user-only table is never read from a repository, trusted or not, and
        # said so once (not silence); it is no key, so it is not listed refused.
        notes.append(("project", PROJECT_TABLE_NOTE))
    for table in USER_ONLY_TABLES:
        proj.pop(table, None)
    env_layer = {k: env[v] for k, v in ENV_KEYS.items() if env.get(v) not in (None, "")}
    # ALR_PROFILE is not a key; an attempt to use it is still reported.
    for key in PROVISIONED_ONLY:
        if key in LIST_FILE_NAMED:
            continue      # ALR_CLIENTS and ALR_COST_CENTERS name the list files, not the keys
        name = f"ALR_{key.upper()}"
        if env.get(name) not in (None, ""):
            env_layer[key] = env[name]
    # Lowest first: a project file sits below the user config (the developer's
    # word is last), and it reaches project facts only.
    layers = [("project", proj), ("user", user), ("env", env_layer), ("flag", dict(flags or {}))]
    files = {"user": user_path, "project": proj_path}
    root = proj_path.parent.parent if proj_path else repository_root(cwd, env)

    def take(key: str, value: Any, source: str) -> Any:
        """``_coerce``, its error naming the config file it came from."""
        try:
            return _coerce(key, value, source)
        except ConfigError as exc:
            if exc.path is None:
                exc.path = files.get(source)
            raise

    values, sources = dict(DEFAULTS), {k: "default" for k in KEYS}
    refused: list[tuple[str, Any, str]] = []
    # A repository's rates need the user's own record for THIS file's bytes:
    # a blanket repo_settings = "trusted" never applies them.
    recorded = (trust_facts.get("project_sha256") is not None
                and trust_facts.get("trusted_sha256") == trust_facts.get("project_sha256"))
    for key in REPO_RATE_KEYS:
        if key in proj and not recorded:
            refused.append((key, proj.pop(key), "project"))
        if key in user:
            refused.append((key, user[key], "user"))
    user = {k: v for k, v in user.items() if k not in REPO_RATE_KEYS}
    layers = [(source, user if source == "user" else layer) for source, layer in layers]
    # The user's [routing] table decides each routing key before any layer is
    # taken. With no entry for a key, a repository's value is refused below as
    # it always was.
    modes, own_routes, allow, routing_refused = _routing_table(user)
    pending = trust_facts.get("project_pending") or {}
    proj_route: dict[str, Any] = {}
    for key in ROUTING_KEYS:
        mode = modes[key]
        if mode == ROUTE_DEFAULT:
            continue
        if key in proj:
            raw = proj.pop(key)
            if mode != ROUTE_FROM_PROJECT:
                routing_refused.append((key, raw, "project", ROUTE_DISABLED_WHY
                                        if mode == ROUTE_DISABLE else ROUTE_OWN_WHY))
            elif recorded:
                proj_route[key] = raw
            else:
                routing_refused.append((key, raw, "project", ROUTE_BLANKET))
        elif key in pending and mode == ROUTE_FROM_PROJECT:
            routing_refused.append((key, pending[key], "project",
                                    ROUTE_CHANGED if trust_facts.get("project_trust")
                                    == TRUST_CHANGED else ROUTE_UNTRUSTED))
        if mode == ROUTE_DISABLE:
            for source, layer in layers:
                if source != "project" and key in layer:
                    routing_refused.append((key, layer.pop(key), source, ROUTE_DISABLED_WHY))
        elif mode == ROUTE_OWN:
            user[key] = own_routes[key]
    # Noted before any layer is taken (the project layer is read first), so a
    # load that fails on a later value still warns of the user's old spelling.
    _note_alias(profile_alias(user.get("profile")))
    for key in [k for k in proj if k in PROJECT_FACTS]:
        # A repository's value of the wrong type or shape, or too large, is
        # refused THAT key only: a project file never fails the load.
        try:
            if _larger_than(proj[key], PROJECT_VALUE_MAX):
                raise ConfigError(f"{key} from project is too large")
            _coerce(key, proj[key], "project")
        except ConfigError:
            refused.append((key, proj.pop(key), "project"))
    for source, layer in layers:
        for key in KEYS:
            if key not in layer:
                continue
            if source == "project" and key not in PROJECT_FACTS:
                # A repository cannot move the record file, set the billing
                # labels or the profile: kept as typed, never taken, the
                # other layers in force.
                refused.append((key, layer[key], source))
                continue
            if key in PROVISIONED_ONLY and source not in ("user", "project"):
                # Kept as typed (an old spelling is not renamed), never taken.
                refused.append((key, layer[key], source))
                continue
            if source == "project" and key in ("tag_checks", *ADDITIVE_LISTS, "default_tags",
                                               "required_tags"):
                continue          # merged below: tighten only, add only, project tags only
            if ((key == "task_class" and isinstance(layer[key], str)
                 and not is_task_class(layer[key]))
                    or (key == "project" and isinstance(layer[key], str)
                        and not valid_project_code(layer[key]))
                    or (key == "local_rates" and local_rates_problem(layer[key]))
                    or (key == PRICE_BOOK_KEYS and not string_list(layer[key]))
                    or (key == "plan_file" and isinstance(layer[key], str)
                        and (plan_file_problem(layer[key]) or (
                            source == "project" and root is not None and layer[key]
                            and not inside(root / layer[key], root))))):
                # Refused where it is set, THAT key only: a value the record
                # schema rejects would make every record stamped with it
                # invalid, and failing the whole load would move the record
                # file. The lower layer's value stays in force.
                refused.append((key, layer[key], source))
                continue
            values[key], sources[key] = take(key, layer[key], source), source
            if key == "profile":
                # Noted as soon as the user layer's profile is taken, so a
                # load that fails on a later layer still warns.
                _note_alias(profile_alias(layer[key]))
    if values["profile"] == PROFILE_MANAGED:
        # The managed profile's provisioned checks always win: a repository
        # neither tightens tag_checks nor adds to work_types, clients or cost_centers there.
        for key in MANAGED_CHECKS:
            if key in proj:
                refused.append((key, proj.pop(key), "project"))
    if "tag_checks" in proj:
        # TIGHTEN ONLY: a repository may raise warn to refuse, never lower it.
        wanted = take("tag_checks", proj["tag_checks"], "project")
        if wanted == TAG_CHECKS_REFUSE and values["tag_checks"] != TAG_CHECKS_REFUSE:
            values["tag_checks"], sources["tag_checks"] = wanted, "project"
        elif wanted != values["tag_checks"]:
            refused.append(("tag_checks", proj["tag_checks"], "project"))
    for listed in ADDITIVE_LISTS:
        if listed not in proj:
            continue
        # ADDITIVE: a repository adds values to the list, never removes one.
        added = [t for t in take(listed, proj[listed], "project")
                 if t not in values[listed]]
        if added:
            before = sources[listed]
            values[listed] = list(values[listed]) + list(dict.fromkeys(added))
            sources[listed] = "project" if before == "default" else f"{before}+project"
    if "required_tags" in proj:
        # A repository may require only its own project-scoped keys (as its
        # default_tags may carry only those), never a credential, identity or
        # attribution key; the user's own list, when set, wins whole.
        raw = proj["required_tags"]
        items = [t for t in re.split(r"[,\s]+", raw) if t] if isinstance(raw, str) else raw
        kept = [t for t in items if t.rstrip(":") in PROJECT_TAG_KEYS]
        refused += [("required_tags", t, "project") for t in items
                    if t.rstrip(":") not in PROJECT_TAG_KEYS]
        if kept and sources["required_tags"] == "default":
            values["required_tags"] = take("required_tags", kept, "project")
            sources["required_tags"] = "project"
    for name, value in proj.items():
        if name not in KEYS:
            # A name that is no key (a differently cased key, a table, a dotted
            # key) is listed too: a repository's attempt is never silent.
            refused.append((name, value, "project"))
    project_tags, outside, invalid = project_default_tags(
        take("default_tags", proj.get("default_tags", []), "project"))
    refused += [("default_tags", tag, "project") for _n, tag in outside]
    project_tags_refused = [n for n, _tag in outside]
    project_tags_invalid = [n for n, _tag in invalid]
    alias = profile_alias(user.get("profile")) if sources["profile"] == "user" else None
    if values["profile"] == PROFILE_MANAGED:
        for key in MANAGED_PROVISIONED_ONLY:
            if key in user:
                values[key], sources[key] = take(key, user[key], "user"), "user"
            else:
                values[key], sources[key] = DEFAULTS[key], "default"
    # A trusted project file's routing values, each within the user's limits
    # (destination first: transmit turns on only with one in force). The
    # environment and a flag still win: the developer's word is last.
    routing_allowed: dict[str, str] = {}
    for key in ("destination", "log_dir", "transmit"):
        if key not in proj_route:
            continue
        found = _route_problem(key, proj_route[key], values, allow, root)
        if isinstance(found, str):
            routing_refused.append((key, proj_route[key], "project", found))
            continue
        if sources[key] in ("env", "flag"):
            continue
        value, rule = found
        if key == "transmit" and value is True:
            rule += (" with the destination from the same file"
                     if sources["destination"] == "project" else " with your own destination")
        values[key], sources[key] = value, "project"
        routing_allowed[key] = rule
    if sources[PRICE_BOOK_KEYS] == "user":
        # Each entry refused (and the key limit) is said at load, by its name and
        # key id, never the key: alr check and /alr-ctl config list these notes.
        from .viewer import orgkeys

        notes += [("user", line) for line in orgkeys.parse(values[PRICE_BOOK_KEYS]).refusals]
    return Config(values, sources,
                  user_tags=take("default_tags", user.get("default_tags", []), "user"),
                  project_tags=project_tags, project_tags_refused=project_tags_refused,
                  project_tags_invalid=project_tags_invalid,
                  user_path=user_path, project_path=proj_path, refused=refused,
                  profile_alias=alias, repo_root=root, notes=notes,
                  routing_modes=modes, routing_allowed=routing_allowed,
                  routing_refused=routing_refused, **trust_facts)


def _larger_than(value: Any, limit: int) -> bool:
    """``value`` (a parsed TOML value) holds more than ``limit`` characters of
    strings and items, counted without recursion and stopping at the limit."""
    size, stack = 0, [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            size += len(item)
        elif isinstance(item, dict):
            size += len(item)
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            size += len(item)
            stack.extend(item)
        else:
            size += 1
        if size > limit:
            return True
    return False


def project_scoped_tag(tag: str) -> bool:
    """A tag a project file's ``default_tags`` may carry: a free tag, or one
    keyed ``project:``, ``task:``, ``client:`` or ``cost_center:`` (exact
    spelling; a differently cased key is another key, so it is refused)."""
    return ":" not in tag or tag.split(":", 1)[0] in PROJECT_TAG_KEYS


def project_default_tags(
        tags: list[str]) -> tuple[list[str], list[tuple[int, str]], list[tuple[int, str]]]:
    """A project file's ``default_tags`` (as read: a list of strings) split the one way the
    load, the emitters and the ``alr trust`` preview read it: the tags it keeps (project
    scoped, ``project_scoped_tag``, and valid, ``check_tag``), the project-scoped-out tags
    it refuses, and the tags that fail the tag pattern, each with its 1-based place in
    the file's list."""
    kept: list[str] = []
    outside: list[tuple[int, str]] = []
    invalid: list[tuple[int, str]] = []
    for n, tag in enumerate(tags, 1):
        if not project_scoped_tag(tag):
            outside.append((n, tag))
        elif check_tag(tag) is not None:
            invalid.append((n, tag))
        else:
            kept.append(tag)
    return kept, outside, invalid


def record_file(cfg: Config, env: Mapping[str, str] | None = None) -> Path:
    """The record file the emitters write and ``/alr-turns`` reads:
    ``$ALR_EMIT_SINK`` (a file) > ``<log_dir>/records.jsonl``."""
    env = os.environ if env is None else env
    if env.get(ENV_SINK_FILE):
        return Path(env[ENV_SINK_FILE])
    override = emit_home_override(env)
    if override is not None and cfg.sources["log_dir"] == "default":
        return override / RECORD_FILE  # ALR_EMIT_HOME relocates the default only
    raw = str(cfg.values["log_dir"])
    if raw == "~":
        return _home(env) / RECORD_FILE
    if raw.startswith(("~/", "~\\")):
        return _home(env) / raw[2:] / RECORD_FILE
    return Path(raw) / RECORD_FILE


def parse_session_value(key: str, raw: str) -> Any:
    """A ``/alr-ctl config <key> <value>`` value, typed for its key."""
    return _coerce(key, raw, "session")
