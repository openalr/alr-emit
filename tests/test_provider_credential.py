"""The ``provider`` and ``credential`` fields.

SPEC §2.2 (``provider``), §2.4 (``credential``), §6. ``provider`` comes only
from what the harness or its process environment exposes (unknown: omitted);
the configuration key ``provider`` overrides it. ``credential`` comes only
from configuration, never holds key material, and is learnt passively: no
network call, no credential store opened.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from capture_support import needs_real_captures

from alr_emit import billing, config
from alr_emit.adapters import claude_code, grok, grok_tui, sdk
from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.record import build_record
from alr_emit.validate import validate_record

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PACKAGE_ROOT / "fixtures"
SCHEMA = PACKAGE_ROOT.parent / "openalr" / "schema" / "alr-0.1.schema.json"

ANTHROPIC_KEY = "sk-ant-api03-" + "Zx9Qw3Er7Ty1Ui5Op8As2Df6Gh0Jk4Lz" * 3
OPENAI_KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0" * 4
XAI_KEY = "xai-" + "Q7w8E9r0T1y2U3i4O5p6A7s8D9f0G1h2J3k4L5z6X7c8V9b0N1m2"
AWS_ID = "AKIAIOSFODNN7EXAMPLE"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
GITHUB = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
SHA256 = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
KEYISH = [ANTHROPIC_KEY, OPENAI_KEY, XAI_KEY, AWS_ID, AWS_SECRET, GITHUB, SHA256,
          "team-" + ANTHROPIC_KEY[-40:], f"label {XAI_KEY}",
          "-----BEGIN PRIVATE KEY-----", "Bearer abc.def", ANTHROPIC_KEY[:12]]
NOT_KEYS = ["team-a-prod", "personal-max", "ASIA-pacific", "billing:research",
            "apikey_01Rj2N8SVvo6BePZj99NhmiT", "wrkspc_01ACMEEXAMPLE0001",
            "8b2a6f3e-1c4d-4e5f-9a0b-1c2d3e4f5a6b", "desk_team", "Team A (prod)"]


@pytest.fixture(autouse=True)
def _fresh_warnings():
    billing._warned.clear()
    yield
    billing._warned.clear()


def _schema_validator():
    jsonschema = pytest.importorskip("jsonschema")
    if not SCHEMA.is_file():
        pytest.skip("openalr schema not beside the package")
    return jsonschema.Draft202012Validator(json.loads(SCHEMA.read_text()))


def _valid(record):
    assert validate_record(record) == (True, ""), record
    _schema_validator().validate(record)
    return record


def _write_user_config(text: str) -> Path:
    path = config.user_config_path(os.environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _base(**kw):
    return build_record(request_id="r1", agent_id="a1", outcome="ok",
                        finished_at="2026-10-23T00:00:00+00:00", cost_usd=None,
                        pricing_source="unknown", **kw)


# ------------------------------------------------------------ the key guard


@pytest.mark.parametrize("value", KEYISH)
def test_key_material_is_recognised(value):
    assert billing.looks_like_key(value)


@pytest.mark.parametrize("before", ["", "(", "[", "-", "_", ".", "@", "|", "team "])
@pytest.mark.parametrize("prefix", billing.KEY_PREFIXES)
def test_a_key_prefix_after_any_non_alphanumeric_is_refused(prefix, before):
    """A prefix at the start or after ANY non-alphanumeric
    character ('(sk-ant-...', 'prod-sk-...', 'me@sk-...') is refused. The
    tail is short and plain so only the prefix rule can refuse it."""
    value = f"{before}{prefix}abcd"
    assert billing.looks_like_key(value) == "a known API-key prefix", value


@pytest.mark.parametrize("value", ["desk_team", "task-list", "risk_low", "ghost", "maska-1",
                                   "chf_unit", "ya290"])
def test_a_prefix_inside_a_word_is_not_refused(value):
    assert billing.looks_like_key(value) is None


@pytest.mark.parametrize("value", NOT_KEYS)
def test_ids_and_aliases_are_not_key_material(value):
    assert billing.looks_like_key(value) is None


@pytest.mark.parametrize("member", ["label", "id"])
@pytest.mark.parametrize("value", KEYISH)
def test_a_keyish_label_or_id_is_dropped_with_a_warning_and_never_echoed(member, value, capsys):
    out = billing.sanitize_credential({member: value, "kind": "api_key"})
    assert out is None  # the only name was refused: nothing left to emit
    err = capsys.readouterr().err
    assert f"{member} refused" in err and "looks like key material" in err
    assert value not in err


def test_a_keyish_member_is_dropped_but_the_rest_kept(capsys):
    out = billing.sanitize_credential({"label": "team-a-prod", "id": ANTHROPIC_KEY,
                                       "kind": "api_key"})
    assert out == {"label": "team-a-prod", "kind": "api_key"}
    assert ANTHROPIC_KEY not in capsys.readouterr().err


def test_extension_members_are_guarded_too():
    out = billing.sanitize_credential({"label": "team-a-prod", "x_fingerprint": SHA256,
                                       "x_last4": "sk-ant-...wxyz", "x_note": "ok"})
    assert out == {"label": "team-a-prod", "x_note": "ok"}


def test_neither_id_nor_label_is_never_emitted():
    assert billing.sanitize_credential({"kind": "api_key"}) is None
    assert billing.sanitize_credential({"id": None, "label": ""}) is None
    assert billing.sanitize_credential({}) is None


def test_a_kind_outside_the_enum_is_dropped(capsys):
    assert billing.sanitize_credential({"label": "x", "kind": "oauth"}) == {"label": "x"}
    err = capsys.readouterr().err
    assert "kind is not one of" in err
    assert "oauth" not in err  # a configured value is never echoed


def _secret_fragments(secret: str, width: int = 8):
    """Every substring of ``secret`` ``width`` characters long."""
    return {secret[i:i + width] for i in range(len(secret) - width + 1)}


def _leaks(text: str, secret: str) -> list[str]:
    return sorted(f for f in _secret_fragments(secret) if f in text)


def test_no_warning_echoes_a_configured_value(capsys):
    """A key mistakenly configured as the kind, as an extension
    member's value or as an extension member's NAME never reaches stderr or
    the warning cache; the warning names the member and the reason only."""
    kind_key = "sk-ant-api03-" + "Mq4Vb8Nc2Xz6Lk0Jh3Gf7Ds1Ap5Oi9Uy" * 2
    member_key = "xai-" + "R4t5Y6u7I8o9P0a1S2d3F4g5H6j7K8l9Z0x1C2v3"
    name_key = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
    out = billing.sanitize_credential({
        "label": "team-a-prod", "kind": kind_key,
        "x_backup": member_key,            # a key as an extension value
        name_key: "anything",               # a key as an extension NAME
        "x_nested": {"k": member_key},      # a non-scalar extension value
    })
    assert out == {"label": "team-a-prod"}
    err = capsys.readouterr().err
    assert "kind is not one of" in err
    assert "extension member 'x_backup' refused" in err  # a benign name may be named
    assert "an extension member" in err     # a keyish name is not
    cache = "\n".join(billing._warned)
    for secret in (kind_key, member_key, name_key):
        assert _leaks(err, secret) == [], secret
        assert _leaks(cache, secret) == [], secret


def test_an_unreadable_config_never_echoes_its_text(capsys, monkeypatch):
    """The stdlib-free parser (Python 3.10) quotes the offending
    value in its error; the warning carries the error's type only."""
    secret = "sk-ant-api03-" + "Pq1Wr2Es3Dt4Fy5Gu6Hi7Jo8Kp9Lq0Mz" * 2
    path = _write_user_config(f"credential_label = {secret}\n")  # unquoted: unparseable
    monkeypatch.setattr(config, "_tomllib", None)
    with pytest.raises(config.ConfigError) as raised:  # the leaking path is the one run
        config.load_toml(path)
    assert secret in str(raised.value)
    assert billing.resolve("anthropic", cwd="") == {"provider": "anthropic"}
    err = capsys.readouterr().err
    assert "config unreadable" in err
    assert _leaks(err, secret) == [] and _leaks("\n".join(billing._warned), secret) == []


def test_the_builder_guards_a_credential_passed_directly():
    record = _valid(_base(credential={"label": ANTHROPIC_KEY, "id": "wrkspc_01ABC"}))
    assert record["credential"] == {"id": "wrkspc_01ABC"}
    assert ANTHROPIC_KEY not in json.dumps(record)
    assert "credential" not in _base(credential={"label": XAI_KEY})
    assert "credential" not in _base(credential={"kind": "workspace"})


def test_the_builder_refuses_an_empty_provider():
    with pytest.raises(ValueError):
        _base(provider="")


def test_the_validator_mirrors_the_schema_on_credential():
    ok = _base()
    assert validate_record({**ok, "credential": {"label": "x"}}) == (True, "")
    assert validate_record({**ok, "credential": {"kind": "api_key"}})[0] is False
    assert validate_record({**ok, "credential": {"label": "x", "kind": "oauth"}})[0] is False
    assert validate_record({**ok, "credential": {"label": ""}})[0] is False
    assert validate_record({**ok, "credential": "team-a"})[0] is False
    assert validate_record({**ok, "provider": ""})[0] is False


# ------------------------------------------------------------ configuration


def test_no_configuration_no_credential_and_the_detected_provider():
    assert billing.resolve(None, cwd="") == {}
    assert billing.resolve("anthropic", cwd="") == {"provider": "anthropic"}


def test_label_only_from_the_user_config():
    _write_user_config('credential_label = "team-a-prod"\n')
    assert billing.resolve(None, cwd="") == {"credential": {"label": "team-a-prod"}}


def test_id_only_when_the_operator_set_it():
    _write_user_config('credential_label = "team-a-prod"\ncredential_kind = "workspace"\n')
    got = billing.resolve("anthropic", cwd="")
    assert got["credential"] == {"kind": "workspace", "label": "team-a-prod"}
    assert "id" not in got["credential"]
    _write_user_config('credential_id = "wrkspc_01ACMEEXAMPLE0001"\n'
                       'credential_kind = "workspace"\n')
    assert billing.resolve(None, cwd="")["credential"] == {
        "kind": "workspace", "id": "wrkspc_01ACMEEXAMPLE0001"}


def test_a_kind_alone_emits_nothing():
    _write_user_config('credential_kind = "api_key"\n')
    assert billing.resolve(None, cwd="") == {}


def test_the_provider_key_overrides_the_detected_one(monkeypatch):
    _write_user_config('provider = "aws.bedrock"\n')
    assert billing.resolve("anthropic", cwd="") == {"provider": "aws.bedrock"}
    monkeypatch.setenv("ALR_PROVIDER", "gcp.vertex_ai")
    assert billing.resolve("anthropic", cwd="") == {"provider": "gcp.vertex_ai"}


def test_a_junk_provider_key_is_ignored(capsys):
    _write_user_config('provider = "https://api.example.invalid/v1 x"\n')
    assert billing.resolve("anthropic", cwd="") == {"provider": "anthropic"}
    assert "config provider" in capsys.readouterr().err


def test_env_and_project_layers(monkeypatch, tmp_path):
    _write_user_config('credential_label = "user-label"\n')
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / ".alr").mkdir()
    (proj / ".alr" / "config.toml").write_text('credential_label = "project-label"\n')
    # A project file never sets a billing label: the user's stays in force.
    assert billing.resolve(None, cwd=str(proj)) == {"credential": {"label": "user-label"}}
    assert billing.resolve(None, cwd="") == {"credential": {"label": "user-label"}}
    monkeypatch.setenv("ALR_CREDENTIAL_LABEL", "env-label")
    assert billing.resolve(None, cwd=str(proj)) == {"credential": {"label": "env-label"}}


def test_a_keyish_configured_label_is_refused(capsys):
    _write_user_config(f'credential_label = "{XAI_KEY}"\n')
    assert billing.resolve("x_ai", cwd="") == {"provider": "x_ai"}
    err = capsys.readouterr().err
    assert "looks like key material" in err and XAI_KEY not in err


def test_an_unreadable_config_never_fails_an_emit(capsys):
    _write_user_config("credential_label = = broken\n")
    assert billing.resolve("anthropic", cwd="") == {"provider": "anthropic"}
    assert "config unreadable" in capsys.readouterr().err


def test_the_new_keys_are_listed_with_their_defaults():
    for key in ("provider", "credential_label", "credential_kind", "credential_id"):
        assert key in config.KEYS and config.DEFAULTS[key] == ""
        assert config.ENV_KEYS[key] == f"ALR_{key.upper()}"
        assert key not in config.SESSION_SETTABLE


# ------------------------------------------------------------ detection tables


@pytest.mark.parametrize("env, want", [
    ({}, "anthropic"),
    ({"CLAUDE_CODE_USE_BEDROCK": "1"}, "aws.bedrock"),
    ({"CLAUDE_CODE_USE_BEDROCK": "true"}, "aws.bedrock"),
    ({"CLAUDE_CODE_USE_BEDROCK": "0"}, "anthropic"),
    ({"CLAUDE_CODE_USE_VERTEX": "1"}, "gcp.vertex_ai"),
    ({"CLAUDE_CODE_USE_VERTEX": "1", "CLAUDE_CODE_USE_BEDROCK": "1"}, None),
    ({"CLAUDE_CODE_USE_FOUNDRY": "1"}, None),
])
def test_claude_code_environment_switches(env, want):
    assert billing.claude_code_env_provider(env) == want


def test_claude_code_reported_provider():
    f = billing.claude_code_reported_provider
    reported = billing.ReportedProvider
    # reported and resolved
    assert f({"m": {"provider": "firstParty"}}) == reported(True, "anthropic")
    assert f({"m": {"provider": "bedrock"}, "n": {"provider": "bedrock"}}) == \
        reported(True, "aws.bedrock")
    assert f({"m": {"provider": "vertex"}}) == reported(True, "gcp.vertex_ai")
    # reported but unresolvable: reported, no provider
    unresolved = reported(True, None)
    assert f({"m": {"provider": "bedrock"}, "n": {"provider": "firstParty"}}) == unresolved
    assert f({"m": {"provider": "somethingNew"}}) == unresolved
    assert f({"m": {"provider": "bedrock"}, "n": {}}) == unresolved
    assert f({"m": {"provider": "bedrock"}, "n": "junk"}) == unresolved
    assert f({"m": {"provider": None}}) == unresolved
    assert f({"m": {"provider": 7}}) == unresolved
    assert f({"m": {"provider": {"name": "bedrock"}}}) == unresolved
    # reported nothing
    for nothing in ({"m": {}}, {"m": {}, "n": {}}, {}, None, "junk"):
        assert f(nothing) == billing.NOT_REPORTED == reported(False, None), nothing


@pytest.mark.parametrize("raw, want", [
    ("xai", "x_ai"), ("anthropic", "anthropic"), ("openai", "openai"),
    ("openrouter", "openrouter"), ("custom", None), ("auto", None), ("", None),
    (None, None), ("https://x y", None),
])
def test_hermes_provider_names(raw, want):
    assert billing.hermes_provider(raw) == want


def test_sdk_client_class_names_the_provider():
    classes = {name: type(name, (), {}) for name in
               ("Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AnthropicVertex", "Other")}
    f = billing.sdk_client_provider
    assert f(classes["Anthropic"]()) == f(classes["AsyncAnthropic"]()) == "anthropic"
    assert f(classes["AnthropicBedrock"]()) == "aws.bedrock"
    assert f(classes["AnthropicVertex"]()) == "gcp.vertex_ai"
    assert f(classes["Other"]()) is None and f(None) is None


# ------------------------------------------------------------ adapter records


def _claude_parsed():
    parsed = claude_code.parse_transcript(FIXTURES / "claude-code" / "transcript-basic.jsonl")
    assert parsed is not None
    return parsed


def test_claude_code_hook_record_carries_anthropic():
    record = _valid(claude_code.record_from_transcript(_claude_parsed(), agent_id="t"))
    assert record["provider"] == "anthropic"
    assert "credential" not in record


def test_claude_code_on_bedrock_and_vertex(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    assert _valid(claude_code.record_from_transcript(
        _claude_parsed(), agent_id="t"))["provider"] == "aws.bedrock"
    monkeypatch.delenv("CLAUDE_CODE_USE_BEDROCK")
    monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "yes")
    assert _valid(claude_code.record_from_transcript(
        _claude_parsed(), agent_id="t"))["provider"] == "gcp.vertex_ai"


def test_claude_code_backfill_omits_the_provider(monkeypatch):
    """A backfill replays old sessions: today's environment says nothing."""
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    record = _valid(claude_code.record_from_transcript(_claude_parsed(), agent_id="t", cwd=""))
    assert "provider" not in record


def test_claude_code_config_override_and_credential():
    _write_user_config('provider = "aws.bedrock"\ncredential_label = "team-a-prod"\n'
                       'credential_kind = "subscription"\n')
    record = _valid(claude_code.record_from_transcript(_claude_parsed(), agent_id="t", cwd=""))
    assert record["provider"] == "aws.bedrock"
    assert record["credential"] == {"kind": "subscription", "label": "team-a-prod"}


@needs_real_captures
def test_claude_p_result_names_its_provider(monkeypatch):
    result = json.loads((FIXTURES / "claude-p" / "result-2.1.296.json").read_text())
    monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "1")  # the harness's own report wins
    record = _valid(claude_code.record_from_print_result(result, agent_id="t"))
    assert record["provider"] == "anthropic"
    result["modelUsage"]["claude-sonnet-5-5"]["provider"] = "bedrock"
    assert _valid(claude_code.record_from_print_result(
        result, agent_id="t"))["provider"] == "aws.bedrock"


def _claude_p_with(rows):
    """The 2.1.296 fixture with its ``modelUsage`` rows' ``provider`` keys
    replaced: ``rows`` maps a model to its provider (``...`` removes the key)."""
    result = json.loads((FIXTURES / "claude-p" / "result-2.1.296.json").read_text())
    (template,) = result["modelUsage"].values()
    usage = {}
    for model, provider in rows.items():
        row = {k: v for k, v in template.items() if k != "provider"}
        if provider is not ...:
            row["provider"] = provider
        usage[model] = row
    result["modelUsage"] = usage
    return result


@pytest.mark.parametrize("rows, want", [
    # reported but unresolvable: no provider, the environment is NOT consulted
    ({"claude-sonnet-5-5": "bedrock", "claude-haiku-5": "firstParty"}, None),  # conflict
    ({"claude-sonnet-5-5": "foundry"}, None),                                   # unknown name
    ({"claude-sonnet-5-5": "bedrock", "claude-haiku-5": ...}, None),            # mixed missing
    ({"claude-sonnet-5-5": None}, None),                                        # null name
    # reported and resolved: the report
    ({"claude-sonnet-5-5": "vertex", "claude-haiku-5": "vertex"}, "gcp.vertex_ai"),
    # reported nothing: the environment
    ({"claude-sonnet-5-5": ..., "claude-haiku-5": ...}, "aws.bedrock"),
    ({}, "aws.bedrock"),
])
@needs_real_captures
def test_claude_p_unresolvable_report_never_falls_back_to_the_environment(
        monkeypatch, rows, want):
    """Only a result whose ``modelUsage`` says NOTHING about the
    provider falls back to ``CLAUDE_CODE_USE_*``; one that reported but
    cannot be resolved (conflict, unknown name, some rows missing) is
    unknown: omitted, never the environment's guess."""
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    result = _claude_p_with(rows)
    assert {k: v.get("provider", ...) for k, v in result["modelUsage"].items()} == rows
    record = _valid(claude_code.record_from_print_result(result, agent_id="t"))
    assert record.get("provider") == want


@needs_real_captures
def test_claude_p_unresolvable_report_still_takes_the_config_provider(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    _write_user_config('provider = "gcp.vertex_ai"\n')
    result = _claude_p_with({"claude-sonnet-5-5": "bedrock", "claude-haiku-5": "firstParty"})
    record = _valid(claude_code.record_from_print_result(result, agent_id="t"))
    assert record["provider"] == "gcp.vertex_ai"


@needs_real_captures
def test_grok_cli_record_is_x_ai():
    payload = json.loads((FIXTURES / "grok" / "result-cost-reported.json").read_text())
    record = _valid(grok.record_from_grok_json(payload, agent_id="t"))
    assert record["provider"] == "x_ai" and "credential" not in record


@needs_real_captures
def test_grok_tui_records_are_x_ai(tmp_path):
    home = tmp_path / "grok-home"
    shutil.copytree(FIXTURES / "grok-tui" / "real-1.0.50" / "grok-home", home)
    sessions = [p for p in (home / "sessions").glob("*/*") if (p / "usage.json").is_file()]
    assert sessions
    records = grok_tui.session_records(sessions[0], agent_id="t", cwd="")
    assert records
    for record in records:
        assert _valid(record)["provider"] == "x_ai"


class _Sink:
    def __init__(self):
        self.records = []

    def __call__(self, record):
        self.records.append(record)


def _hermes_turn(*providers):
    sink = _Sink()
    obs = AlrEmitObserver(agent_id="t", record_sink=sink)
    for i, provider in enumerate(providers):
        kwargs = {} if provider is None else {"provider": provider}
        obs.capture_api_usage(turn_id="t1", session_id="s1", usage={"input_tokens": 1 + i},
                              model="m", **kwargs)
    obs.flush_turn(turn_id="t1", session_id="s1")
    (record,) = sink.records
    return _valid(record)


def test_hermes_record_takes_the_payload_provider():
    assert _hermes_turn("xai", "xai")["provider"] == "x_ai"
    assert _hermes_turn("openrouter")["provider"] == "openrouter"


def test_hermes_unknown_or_mixed_provider_is_omitted():
    assert "provider" not in _hermes_turn(None)
    assert "provider" not in _hermes_turn("xai", None)
    assert "provider" not in _hermes_turn("xai", "anthropic")
    assert "provider" not in _hermes_turn("custom")


def test_hermes_auxiliary_record_takes_its_call_provider():
    sink = _Sink()
    obs = AlrEmitObserver(agent_id="t", record_sink=sink)
    obs.capture_auxiliary_usage(session_id="s1", api_request_id="aux-1", aux_task="title",
                                usage={"input_tokens": 3}, model="m", provider="anthropic")
    (record,) = sink.records
    assert _valid(record)["provider"] == "anthropic"


def test_hermes_credential_from_config():
    _write_user_config('credential_label = "hermes-xai"\ncredential_kind = "api_key"\n')
    record = _hermes_turn("xai")
    assert record["credential"] == {"kind": "api_key", "label": "hermes-xai"}


USAGE = {"input_tokens": 10, "output_tokens": 5}


def test_sdk_provider_only_when_the_caller_or_client_exposes_it():
    assert "provider" not in _valid(sdk.record_from_sdk_usage(USAGE, agent_id="t"))
    assert _valid(sdk.record_from_sdk_usage(
        USAGE, agent_id="t", provider="anthropic"))["provider"] == "anthropic"
    bedrock = type("AnthropicBedrock", (), {})()
    assert _valid(sdk.record_from_sdk_usage(
        USAGE, agent_id="t", client=bedrock))["provider"] == "aws.bedrock"
    other = type("SomeProxyClient", (), {})()
    assert "provider" not in sdk.record_from_sdk_usage(USAGE, agent_id="t", client=other)


def test_sdk_session_turns_children_and_close_carry_the_provider():
    vertex = type("AnthropicVertex", (), {})()
    session = sdk.SdkSession("t", "sess-1", client=vertex, cost_in_session=True)
    turn = session.turn()
    turn.add(USAGE)
    kid = session.child(turn)
    kid_turn = kid.turn()
    kid_turn.add(USAGE)
    kid_turn.end()
    turn.end()
    session.close(cost_usd=0.01)
    assert len(session.records) == 3
    for record in session.records:
        assert _valid(record)["provider"] == "gcp.vertex_ai"


# ------------------------------------------------------------ passively only


@pytest.fixture
def sealed(monkeypatch, tmp_path):
    """A tmp HOME with every credential store a harness keeps, and a process
    that fails the test on any socket, credential-file read or subprocess
    (a keychain query) while records are built."""
    home = tmp_path / "home"
    stores = [
        home / ".claude" / ".credentials.json",
        home / ".claude.json",
        home / ".hermes" / "auth.json",
        home / ".hermes" / ".env",
        home / ".grok" / "auth.json",
        home / ".grok" / "user-settings.json",
        home / ".aws" / "credentials",
        home / ".config" / "gcloud" / "application_default_credentials.json",
        home / ".netrc",
    ]
    for path in stores:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"apiKey": "%s"}' % ANTHROPIC_KEY)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC_KEY)
    monkeypatch.setenv("XAI_API_KEY", XAI_KEY)
    forbidden = {str(p.resolve()) for p in stores}
    touched: list[str] = []

    def _check(target):
        try:
            name = str(Path(os.fsdecode(target)).resolve())
        except (TypeError, ValueError, OSError):
            return
        if name in forbidden or "keychain" in name.lower():
            touched.append(name)
            raise AssertionError(f"credential store read: {name}")

    real_open, real_os_open, real_path_open = io.open, os.open, Path.open

    def guarded_open(file, *args, **kwargs):
        if not isinstance(file, int):
            _check(file)
        return real_open(file, *args, **kwargs)

    def guarded_os_open(path, *args, **kwargs):
        _check(path)
        return real_os_open(path, *args, **kwargs)

    # Path.open (and so read_text/read_bytes) is guarded on its own: on Python
    # 3.10 it opens through pathlib's accessor, which bound io.open when
    # pathlib was imported, so patching io.open does not reach it there.
    def guarded_path_open(self, *args, **kwargs):
        _check(self)
        return real_path_open(self, *args, **kwargs)

    def no_socket(*args, **kwargs):
        touched.append("socket")
        raise AssertionError("network: a socket was opened while building a record")

    def no_subprocess(*args, **kwargs):
        touched.append("subprocess")
        raise AssertionError("a subprocess (keychain/secret tool) was started")

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    return touched


@needs_real_captures
def test_no_network_and_no_credential_store_while_building_records(sealed, tmp_path):
    _write_user_config('credential_label = "team-a-prod"\ncredential_kind = "api_key"\n')
    built = [
        claude_code.record_from_transcript(_claude_parsed(), agent_id="t"),
        claude_code.record_from_transcript(_claude_parsed(), agent_id="t", cwd=""),
        claude_code.record_from_print_result(
            json.loads((FIXTURES / "claude-p" / "result-2.1.296.json").read_text()),
            agent_id="t"),
        grok.record_from_grok_json(
            json.loads((FIXTURES / "grok" / "result-cost-reported.json").read_text()),
            agent_id="t"),
        sdk.record_from_sdk_usage(USAGE, agent_id="t",
                                  client=type("Anthropic", (), {})()),
        _hermes_turn("xai"),
    ]
    home = tmp_path / "grok-home"
    shutil.copytree(FIXTURES / "grok-tui" / "real-1.0.50" / "grok-home", home)
    sess = next(p for p in (home / "sessions").glob("*/*") if (p / "usage.json").is_file())
    built += grok_tui.session_records(sess, agent_id="t", cwd="")
    assert sealed == []
    for record in built:
        _valid(record)
        assert record["credential"] == {"kind": "api_key", "label": "team-a-prod"}
        text = json.dumps(record)
        assert ANTHROPIC_KEY not in text and XAI_KEY not in text
        assert ANTHROPIC_KEY[:16] not in text and XAI_KEY[-8:] not in text


def test_the_sealed_fixture_does_catch_a_store_read(sealed):
    with pytest.raises(AssertionError):
        open(Path(os.environ["HOME"]) / ".claude" / ".credentials.json").read()
    with pytest.raises(AssertionError):
        (Path(os.environ["HOME"]) / ".hermes" / "auth.json").read_text()
    with pytest.raises(AssertionError):
        (Path(os.environ["HOME"]) / ".aws" / "credentials").read_bytes()
    with pytest.raises(AssertionError):
        with (Path(os.environ["HOME"]) / ".netrc").open() as f:
            f.read()
    with pytest.raises(AssertionError):
        socket.socket()
    sealed.clear()
