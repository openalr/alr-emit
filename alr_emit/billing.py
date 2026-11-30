"""Who billed the work: the ``provider`` field and the ``credential`` object
(SPEC §2.2 ``provider``, §2.4 ``credential``, §6).

``provider`` is set ONLY from what the harness or its process environment
already exposes (each adapter passes what it saw, as ``detected``), as an
OpenTelemetry ``gen_ai.provider.name`` value where one applies. Unknown is
omitted, never guessed. The configuration key ``provider`` overrides it.

``credential`` comes ONLY from configuration: ``credential_label``,
``credential_kind`` and ``credential_id`` (user/project TOML, ``ALR_*``
environment, flags; see ``alr_emit.config``). It is emitted only when
configured, and never without an ``id`` or a ``label``. An ``id`` is
emitted only when the operator set ``credential_id`` explicitly: it is
never derived and has no default (an account-identifying id is opt-in).

Never secret (SPEC §2.4 MUST NOT): a configured label or id that looks like key
material (a known key prefix such as ``sk-``, ``sk-ant-``, ``xai-``,
``ghp_``; an AWS ``AKIA...`` key id; a long high-entropy token; a hex
digest; a PEM block)
is DROPPED with one stderr warning and never emitted. The check is a
heuristic backstop, not a licence: never configure key material.

Passively only: nothing here makes a network call, and nothing opens a
credential store (a key file, a keychain, a secrets manager). The only
files read are the emitter's own configuration files.
"""

from __future__ import annotations

import math
import os
import re
import sys
from collections import Counter
from collections.abc import Mapping
from typing import Any, NamedTuple

from .display import clean

CREDENTIAL_KINDS = ("api_key", "subscription", "workspace", "other")
CREDENTIAL_MEMBERS = ("kind", "id", "label")

# OpenTelemetry gen_ai.provider.name well-known values used here.
ANTHROPIC = "anthropic"
AWS_BEDROCK = "aws.bedrock"
GCP_VERTEX_AI = "gcp.vertex_ai"
X_AI = "x_ai"

# A provider identifier: what a configured or harness-reported value must
# look like to be emitted (no spaces, no URLs, no key-sized blobs).
_PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")

# Key prefixes refused anywhere a token starts: at the start of the value or
# after ANY non-alphanumeric character ('(sk-...', 'prod-sk-...', 'me@sk-...');
# inside a word ('desk_team') they are not a token start.
KEY_PREFIXES = (
    "sk-", "sk_", "rk_live_", "rk_test_", "pk_live_", "xai-",
    "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-", "AIza",
    "xoxb-", "xoxp-", "xoxa-", "hf_", "gsk_", "pplx-", "r8_", "ya29.",
)
_PREFIX_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:" + "|".join(re.escape(p) for p in KEY_PREFIXES) + r")"
)
# AWS access key ids: the prefix alone would refuse an alias like "ASIA-pacific".
_AWS_KEY_RE = re.compile(r"(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{12,}")
_PEM_RE = re.compile(r"-----BEGIN [A-Z ]*(PRIVATE KEY|KEY)-----")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+\S")
_ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9]{32,}")
_BASE64_TOKEN_RE = re.compile(r"^[A-Za-z0-9+/=]{40,}$")
_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]{32,}")

_warned: set[str] = set()


def _warn(message: str) -> None:
    """One stderr line per distinct message per process (a backfill builds
    thousands of records; the operator needs the warning once)."""
    if message in _warned:
        return
    _warned.add(message)
    print(f"alr-emit: {clean(message)}", file=sys.stderr)


def _entropy(text: str) -> float:
    counts = Counter(text)
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def looks_like_key(value: str) -> str | None:
    """Why ``value`` looks like key material or a value derived from it
    (None when it does not). Legitimate ids (a UUID, ``apikey_01...``,
    ``wrkspc_01...``) and operator aliases (``team-a-prod``) pass."""
    if _PREFIX_RE.search(value):
        return "a known API-key prefix"
    if _AWS_KEY_RE.search(value):
        return "an AWS access key id"
    if _PEM_RE.search(value):
        return "a PEM key block"
    if _BEARER_RE.search(value):
        return "a bearer token"
    for run in _ALNUM_RUN_RE.findall(value):
        has_alpha = any(c.isalpha() for c in run)
        has_digit = any(c.isdigit() for c in run)
        if has_alpha and has_digit and _entropy(run) >= 3.5:
            return "a long high-entropy token"
    if _HEX_RUN_RE.search(value):
        return "a hex digest (a hash is derived key material)"
    if _BASE64_TOKEN_RE.match(value) and any(c.isdigit() for c in value) \
            and any(c.isalpha() for c in value):
        return "a long base64 token"
    return None


def _member_name(key: str) -> str:
    """How a warning names a credential member: ``kind`` / ``id`` /
    ``label`` by name, an extension member by its name only when the name
    itself does not look like key material. A warning names the member and
    the reason, never a configured VALUE (it may be the key)."""
    if key in CREDENTIAL_MEMBERS:
        return key
    if looks_like_key(key):
        return "an extension member"
    return f"extension member {key!r}"


def normalize_provider(value: Any) -> str | None:
    """A provider identifier fit to emit, or None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or not _PROVIDER_RE.fullmatch(value) or looks_like_key(value):
        return None
    return value


def sanitize_credential(value: Any, *, source: str = "credential") -> dict[str, Any] | None:
    """The ``credential`` object fit to emit, or None.

    Each string member (extension members included) that looks like key
    material is dropped with a warning, as is an extension member whose
    NAME looks like key material; a ``kind`` outside the enum is dropped
    with a warning; an object left with neither ``id`` nor ``label`` is not
    emitted at all. No warning echoes a value (see ``_member_name``).
    """
    if value is None:
        return None
    if not isinstance(value, Mapping):
        _warn(f"{source}: not an object; credential not emitted")
        return None
    out: dict[str, Any] = {}
    for key, member in value.items():
        if member is None or member == "":
            continue
        if not isinstance(key, str):
            continue
        name = _member_name(key)
        if key not in CREDENTIAL_MEMBERS and looks_like_key(key):
            _warn(f"{source}: {name} refused: its name looks like key material; "
                  "not emitted")
            continue
        if key == "kind":
            if member not in CREDENTIAL_KINDS:
                _warn(f"{source}: kind is not one of {CREDENTIAL_KINDS}; "
                      "kind not emitted")
                continue
            out[key] = member
            continue
        if not isinstance(member, str):
            if key in ("id", "label"):
                _warn(f"{source}: {key} must be a string; not emitted")
                continue
            # an extension member: only strings, numbers and booleans, never nested
            if not isinstance(member, (int, float, bool)):
                _warn(f"{source}: {name} is not a scalar; not emitted")
                continue
            out[key] = member
            continue
        why = looks_like_key(member)
        if why:
            # Never echo the value: it may BE the key.
            _warn(f"{source}: {name} refused: it looks like key material ({why}); "
                  "a credential names a key, it never holds or fingerprints one. "
                  "Not emitted.")
            continue
        out[key] = member
    if not out.get("id") and not out.get("label"):
        if out:
            _warn(f"{source}: no usable id or label; credential not emitted")
        return None
    return out


def credential_from_config(values: Mapping[str, Any]) -> dict[str, Any] | None:
    """The credential the configuration names (``credential_label``,
    ``credential_kind``, ``credential_id``), or None when none is configured."""
    raw = {
        "kind": values.get("credential_kind") or None,
        "id": values.get("credential_id") or None,
        "label": values.get("credential_label") or None,
    }
    if not any(raw.values()):
        return None
    return sanitize_credential(raw, source="config credential")


def provider_from_config(values: Mapping[str, Any]) -> str | None:
    raw = values.get("provider") or None
    if raw is None:
        return None
    value = normalize_provider(raw)
    if value is None:
        _warn("config provider is not a provider identifier "
              "(letters, digits, '.', '_', ':', '-'); ignored")
    return value


def resolve(detected: str | None = None, *,
            cwd: str | os.PathLike[str] | None = None,
            env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``{"provider": ..., "credential": ...}`` for a record built now, only
    the members that are known; spread it into ``build_record``.

    ``detected`` is what the adapter saw the harness expose. ``cwd``: None
    is the process working directory, "" is no project config (a backfill
    replays old sessions). A configuration that cannot be read leaves both
    fields to ``detected`` alone, with a warning: this never fails an emit.
    """
    from alr_emit import config  # deferred: config imports nothing from here

    out: dict[str, Any] = {}
    provider = normalize_provider(detected)
    try:
        if cwd is None:
            try:
                cwd = os.getcwd()
            except OSError:
                cwd = None
        cfg = config.load_config(cwd or None, env)
    except Exception as exc:  # noqa: BLE001 - never fail an emission over config
        # The error's text may quote a configured value (the stdlib-free
        # parser does): name its type only.
        _warn(f"config unreadable ({type(exc).__name__}); provider as detected, "
              "no credential (detail withheld: it may quote a configured value)")
        cfg = None
    if cfg is not None:
        provider = provider_from_config(cfg.values) or provider
        credential = credential_from_config(cfg.values)
        if credential is not None:
            out["credential"] = credential
    if provider is not None:
        out["provider"] = provider
    return out


# ------------------------------------------------ harness-specific detection

def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def claude_code_env_provider(env: Mapping[str, str] | None = None) -> str | None:
    """Claude Code's provider from its process environment.

    ``CLAUDE_CODE_USE_BEDROCK`` truthy: ``aws.bedrock``;
    ``CLAUDE_CODE_USE_VERTEX`` truthy: ``gcp.vertex_ai``; neither (and no
    other ``CLAUDE_CODE_USE_*`` provider switch): ``anthropic``. More than
    one switch, or a switch this table does not know (``..._FOUNDRY``):
    None. Unknown is omitted, never guessed.
    """
    env = os.environ if env is None else env
    switches = {k for k, v in env.items()
                if k.startswith("CLAUDE_CODE_USE_") and _truthy(v)}
    known = {"CLAUDE_CODE_USE_BEDROCK": AWS_BEDROCK, "CLAUDE_CODE_USE_VERTEX": GCP_VERTEX_AI}
    if not switches:
        return ANTHROPIC
    if len(switches) == 1:
        (only,) = switches
        return known.get(only)
    return None


# Claude Code's own provider names (``modelUsage[*].provider`` in a
# ``claude -p`` result).
_CLAUDE_CODE_PROVIDERS = {
    "firstParty": ANTHROPIC,
    "bedrock": AWS_BEDROCK,
    "vertex": GCP_VERTEX_AI,
}


class ReportedProvider(NamedTuple):
    """What a harness's own output said about the provider.

    ``reported`` False: it said nothing, so the caller MAY fall back to the
    process environment. ``reported`` True: it said something, and
    ``provider`` is the resolved value or None when the report cannot be
    resolved (conflicting, an unknown name, some rows silent); the caller
    then MUST NOT fall back to the environment (that would attribute the
    work to a guess): the provider is unknown, omitted unless the
    configuration sets one.
    """

    reported: bool
    provider: str | None


NOT_REPORTED = ReportedProvider(False, None)


def claude_code_reported_provider(model_usage: Any) -> ReportedProvider:
    """What a ``claude -p`` result's ``modelUsage`` rows say about the provider.

    No row carries a ``provider`` key (or there are no rows):
    ``NOT_REPORTED``. Every row carries one, they agree, and the name is
    known: that provider. Anything else (rows disagree, an unknown or
    non-string name, some rows carry the key and others do not): reported,
    unresolved (``ReportedProvider(True, None)``).
    """
    if not isinstance(model_usage, Mapping) or not model_usage:
        return NOT_REPORTED
    rows = list(model_usage.values())
    carrying = [row for row in rows if isinstance(row, Mapping) and "provider" in row]
    if not carrying:
        return NOT_REPORTED
    if len(carrying) != len(rows):
        return ReportedProvider(True, None)
    if not all(isinstance(row["provider"], str) for row in carrying):
        return ReportedProvider(True, None)  # also keeps a dict out of the set
    names = {row["provider"] for row in carrying}
    if len(names) != 1:
        return ReportedProvider(True, None)
    (name,) = names
    return ReportedProvider(True, _CLAUDE_CODE_PROVIDERS.get(name))


# Hermes provider ids (the ``provider`` kwarg of ``post_api_request`` /
# ``post_auxiliary_call``) that have an OpenTelemetry well-known value.
_HERMES_PROVIDERS = {
    "anthropic": ANTHROPIC,
    "openai": "openai",
    "xai": X_AI,
    "x-ai": X_AI,
    "x_ai": X_AI,
    "deepseek": "deepseek",
    "mistral": "mistral_ai",
    "groq": "groq",
    "cohere": "cohere",
    "perplexity": "perplexity",
    "gemini": "gcp.gemini",
    "bedrock": AWS_BEDROCK,
    "vertex": GCP_VERTEX_AI,
}
# Hermes values that name no service: omitted.
_HERMES_UNNAMED = frozenset({"custom", "auto", "local", "none", "unknown"})

# xAI model ids: a bare ``grok-...`` id, or one a router names under xAI's vendor prefix.
_XAI_MODEL = re.compile(r"(?:x-?ai/)?grok-", re.IGNORECASE)


def xai_usage(provider: Any = None, model: Any = None) -> bool:
    """Whether a call's usage is xAI's, by an explicit field only: the provider names xAI
    (``xai``, ``x-ai``, ``x_ai``), or the model id is an xAI model (``grok-...``,
    ``x-ai/grok-...``). Never judged from the token counts."""
    if isinstance(provider, str) and _HERMES_PROVIDERS.get(provider.strip().lower()) == X_AI:
        return True
    return isinstance(model, str) and _XAI_MODEL.match(model.strip()) is not None


def fold_xai_reasoning(tokens: dict[str, int]) -> dict[str, int]:
    """xAI reports reasoning tokens BESIDE the completion (output) tokens and bills them at
    the output rate, so a record's ``output`` is completion + reasoning, and ``reasoning``
    stays as the breakdown of it (``reasoning`` is never an addition to ``output``)."""
    reasoning = tokens.get("reasoning") or 0
    if reasoning > 0:
        tokens["output"] = (tokens.get("output") or 0) + reasoning
    return tokens


def hermes_provider(value: Any) -> str | None:
    """A Hermes hook payload's ``provider`` as a record ``provider``: the
    OpenTelemetry value where one applies, else the harness's own id
    verbatim (SPEC: MAY use another identifier); None when absent or when
    it names no service (``custom``, ``auto``)."""
    if not isinstance(value, str) or not value.strip():
        return None
    name = value.strip()
    if name.lower() in _HERMES_UNNAMED:
        return None
    return _HERMES_PROVIDERS.get(name.lower()) or normalize_provider(name)


# Anthropic SDK client classes and the provider each one bills through.
_SDK_CLIENTS = {
    "Anthropic": ANTHROPIC,
    "AsyncAnthropic": ANTHROPIC,
    "AnthropicBedrock": AWS_BEDROCK,
    "AsyncAnthropicBedrock": AWS_BEDROCK,
    "AnthropicVertex": GCP_VERTEX_AI,
    "AsyncAnthropicVertex": GCP_VERTEX_AI,
}


def sdk_client_provider(client: Any) -> str | None:
    """The provider an Anthropic SDK client's class names (by class name,
    no import, no attribute read beyond the type); None when unknown."""
    if client is None:
        return None
    return _SDK_CLIENTS.get(type(client).__name__)
