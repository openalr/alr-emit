"""``price_book_keys``: organization price-book keys, from the user (or provisioned) config only.

Each entry is ``NAME:KEY``. A malformed entry is refused with its own line;
more keys than fit beside the built-in key (``pricesig.MAX_KEYS``, the
built-in key counted) are refused with one line naming each by its name and
key id, and none of them is trusted. A repository, an ``ALR_*`` variable or
a flag never adds a key: each attempt is refused and listed. A key is shown
by its name and key id, never in full. Every config read runs under both TOML
readers. The keys are generated here at run time; nothing here signs with a
committed key.
"""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path

import pytest
from alr_emit import commands as cmd
from alr_emit import config as cf
from alr_emit.viewer import cli as viewer_cli
from alr_emit.viewer import orgkeys, pricesig

S = "5e551011-0000-4000-8000-0000000000a7"


def new_public_key() -> str:
    """A fresh synthetic public key, 44 characters of base64; its private half is discarded."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each config test twice: this interpreter's TOML reader, and the stdlib-free
    reader Python 3.10 uses (forced here on any Python)."""
    if request.param == "stdlib-free reader":
        monkeypatch.setattr(cf, "_tomllib", None)
    return request.param


@pytest.fixture
def where(tmp_path, monkeypatch):
    """(env, clone, user config path, project file path)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "ALR_EMIT_HOME": str(tmp_path / "emit")}
    for name in list(os.environ):
        if name.startswith("ALR_"):
            monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    (clone / ".alr").mkdir()
    user = Path(env["XDG_CONFIG_HOME"]) / "openalr" / "config.toml"
    user.parent.mkdir(parents=True)
    monkeypatch.chdir(clone)
    return env, clone, user, clone / ".alr" / "config.toml"


def _keys_line(*entries: str) -> str:
    return "price_book_keys = [" + ", ".join(f'"{e}"' for e in entries) + "]\n"


# ------------------------------------------------------------ one key, from the user config

def test_one_organization_key_in_the_user_config_is_trusted(where, reader):
    env, clone, user, _proj = where
    key = new_public_key()
    user.write_text(_keys_line(f"acme:{key}"), encoding="utf-8")
    org = orgkeys.configured(env)
    assert [(k.name, k.text) for k in org.keys] == [("acme", key)] and org.refusals == []
    assert org.keys[0].key_id == pricesig.key_id(key)
    c = cf.load_config(clone, env)
    assert (c.values["price_book_keys"], c.sources["price_book_keys"]) == ([f"acme:{key}"],
                                                                           "user")
    assert c.notes == [] and c.refused == []


def test_the_key_is_shown_by_name_and_id_never_in_full(where, reader):
    env, clone, user, _proj = where
    key = new_public_key()
    user.write_text(_keys_line(f"acme:{key}"), encoding="utf-8")
    shown = f"[acme (key id {pricesig.key_id(key)})]"
    lines = viewer_cli._config_refused_lines()
    assert f"config: price_book_keys = {shown}  (user)" in lines
    text = cmd.run("/alr-ctl config", cmd.Context(harness="grok-cli", session_id=S,
                                                  env=dict(env), cwd=str(clone),
                                                  who="tester")).text
    assert f"price_book_keys = {shown}  (user)" in text
    for out in ("\n".join(lines), text):
        assert key not in out and key[:20] not in out


def test_with_no_key_configured_none_is_trusted(where, reader):
    env, clone, user, _proj = where
    user.write_text('project = "p1"\n', encoding="utf-8")
    assert orgkeys.configured(env).keys == ()
    c = cf.load_config(clone, env)
    assert (c.values["price_book_keys"], c.sources["price_book_keys"]) == ([], "default")


# ------------------------------------------------------------ malformed entries, one line each

GOOD = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="     # RFC 8032 TEST 1, public


ACME = "price_book_keys entry 1 (acme): refused: "
LENGTH = "characters; a key is 44 characters of base64 (32 bytes)"
NOT_CANONICAL = ACME + "the key is not canonical padded base64 for 32 bytes"
BAD_NAME = ("price_book_keys entry 1: refused: the name must be 1 to 32 letters, digits, "
            "'.', '_' or '-', starting with a letter or digit")


@pytest.mark.parametrize("entry, line", [
    ("acme:" + GOOD[:-4], ACME + "the key is 40 " + LENGTH),
    ("acme:" + GOOD + "AAAA", ACME + "the key is 48 " + LENGTH),
    ("acme:" + "!" * 44, ACME + "the key is not base64"),
    ("acme:" + GOOD[:-2] + "R=", NOT_CANONICAL),
    ("acme:" + "A" * 44, NOT_CANONICAL),
    ("acme:" + pricesig.PRODUCTION_KEY,
     ACME + "it is the key built into this release, which is always trusted"),
    (GOOD, "price_book_keys entry 1: refused: not NAME:KEY (a name, a colon, then the key)"),
    ("-acme:" + GOOD, BAD_NAME),
    ("a" * 33 + ":" + GOOD, BAD_NAME),
    ("ac\\u001bme:" + GOOD, BAD_NAME),
])
def test_a_malformed_entry_is_refused_with_its_own_line(where, reader, entry, line):
    env, clone, user, _proj = where
    user.write_text(_keys_line(entry), encoding="utf-8")
    org = orgkeys.configured(env)
    assert org.keys == () and org.refusals == [line]
    c = cf.load_config(clone, env)
    assert ("user", line) in c.notes
    check = viewer_cli._config_refused_lines()
    assert f"config: {line} ({user})" in check
    assert GOOD not in "\n".join(check) and chr(27) not in "\n".join(check)


def test_a_repeated_key_or_name_is_refused_and_the_first_kept(where, reader):
    env, _clone, user, _proj = where
    other = new_public_key()
    user.write_text(_keys_line(f"acme:{GOOD}", f"beta:{GOOD}", f"acme:{other}"),
                    encoding="utf-8")
    org = orgkeys.configured(env)
    assert [k.name for k in org.keys] == ["acme"]
    assert org.refusals == [
        "price_book_keys entry 2 (beta): refused: the same key as entry 1 (acme)",
        "price_book_keys entry 3 (acme): refused: the name is already entry 1's"]


def test_an_entry_that_is_not_a_string_is_refused():
    org = orgkeys.parse([1, f"acme:{GOOD}"])
    assert [k.name for k in org.keys] == ["acme"]
    assert org.refusals == [('price_book_keys entry 1: refused: not a string; an entry is '
                             '"NAME:KEY"')]


@pytest.mark.parametrize("value", ['"acme:' + GOOD + '"', "true", "[1, 2]"])
def test_a_value_that_is_not_a_list_of_strings_is_refused_whole(where, reader, value):
    env, clone, user, _proj = where
    user.write_text(f"price_book_keys = {value}\n", encoding="utf-8")
    assert orgkeys.configured(env).keys == ()
    c = cf.load_config(clone, env)          # the load itself never fails on this key
    assert c.values["price_book_keys"] == [] and c.sources["price_book_keys"] == "default"
    assert [(k, s) for k, _v, s in c.refused] == [("price_book_keys", "user")]
    lines = viewer_cli._config_refused_lines()
    assert GOOD not in "\n".join(lines)
    shown = "<not a list; not shown>" if value != "[1, 2]" else (
        "[<malformed entry; not shown>, <malformed entry; not shown>]")
    assert (f"config: price_book_keys = {shown} from user ({user}): refused (a one-line list "
            'of "NAME:KEY" strings; no organization key is trusted)') in lines


def test_more_entries_than_are_read_are_refused_whole():
    keys = [f"k{n}:{GOOD}" for n in range(orgkeys.MAX_ENTRIES + 1)]
    org = orgkeys.parse(keys)
    assert org.keys == ()
    assert org.refusals == [("price_book_keys: refused: 17 entries; at most 16 are read, so "
                             "no organization key is trusted")]


def test_a_user_config_that_cannot_be_read_trusts_no_organization_key(where):
    env, _clone, user, _proj = where
    user.write_bytes(b"price_book_keys = [\"acme:" + GOOD.encode() + b"\"]\n\xff\xfe\n")
    org = orgkeys.configured(env)
    assert org.keys == ()
    assert org.refusals == [("price_book_keys not read: the user config cannot be read, so "
                             "no organization key is trusted")]


# ------------------------------------------------------------ the key limit

def test_two_organization_keys_are_refused_loudly_and_none_is_trusted(where, reader):
    """MAX_KEYS counts the built-in key: with one built-in key, one organization key fits."""
    env, clone, user, _proj = where
    assert pricesig.MAX_KEYS == 2 and pricesig.TRUSTED_KEYS == (pricesig.PRODUCTION_KEY,)
    first, second = new_public_key(), new_public_key()
    user.write_text(_keys_line(f"acme:{first}", f"beta:{second}"), encoding="utf-8")
    org = orgkeys.configured(env)
    line = ("price_book_keys: refused: 2 organization keys are configured "
            f"(acme (key id {pricesig.key_id(first)}), beta (key id "
            f"{pricesig.key_id(second)})); alr trusts at most 2 price-book keys, the "
            "built-in key included, so at most 1 organization key; none of them is trusted "
            "(the built-in key still is)")
    assert org.keys == () and org.refusals == [line]
    assert ("user", line) in cf.load_config(clone, env).notes
    assert f"config: {line} ({user})" in viewer_cli._config_refused_lines()
    # the line counts the configured keys: never the first taken silently
    assert orgkeys.parse([f"acme:{first}"]).keys[0].text == first


def test_one_good_key_beside_a_malformed_one_is_trusted(where, reader):
    env, _clone, user, _proj = where
    key = new_public_key()
    user.write_text(_keys_line(f"acme:{key}", "beta:short"), encoding="utf-8")
    org = orgkeys.configured(env)
    assert [k.name for k in org.keys] == ["acme"]
    assert org.refusals == [("price_book_keys entry 2 (beta): refused: the key is 5 "
                             "characters; a key is 44 characters of base64 (32 bytes)")]


# ------------------------------------------------------------ never from a repository

@pytest.mark.parametrize("mode", ["trusted", "ask-with-record"])
def test_a_repository_never_adds_a_key_and_its_attempt_is_listed(where, reader, mode):
    env, clone, user, proj = where
    key = new_public_key()
    proj.write_text(_keys_line(f"repo:{key}") + 'project = "repo-proj"\n', encoding="utf-8")
    if mode == "trusted":
        user.write_text('repo_settings = "trusted"\n', encoding="utf-8")
    else:
        assert viewer_cli.main(["trust", "--yes"], out=io.StringIO()) == 0
    c = cf.load_config(clone, env)
    assert c.project_trust in cf.APPLIED_TRUST
    assert c.values["project"] == "repo-proj"                 # the file applied
    assert c.values["price_book_keys"] == [] and c.sources["price_book_keys"] == "default"
    assert ("price_book_keys", [f"repo:{key}"], "project") in c.refused
    assert "price_book_keys" in cf.project_refusal_line(c)
    assert cf.refusal_reason("price_book_keys", "project") == cf.REPO_MAY_NOT
    assert orgkeys.configured(env).keys == ()
    text = cmd.run("/alr-ctl config", cmd.Context(harness="grok-cli", session_id=S,
                                                  env=dict(env), cwd=str(clone),
                                                  who="tester")).text
    assert (f"  price_book_keys = [repo (key id {pricesig.key_id(key)})] from project: "
            f"refused ({cf.REPO_MAY_NOT})") in text
    assert key not in text
    warning = [x for x in viewer_cli._config_refused_lines() if x.startswith("warning: ")]
    assert len(warning) == 1 and "price_book_keys" in warning[0] and key not in warning[0]


def test_an_environment_variable_never_adds_a_key(where, reader, monkeypatch):
    env, clone, _user, _proj = where
    key = new_public_key()
    monkeypatch.setenv("ALR_PRICE_BOOK_KEYS", f"acme:{key}")
    run_env = dict(env, ALR_PRICE_BOOK_KEYS=f"acme:{key}")
    assert "price_book_keys" not in cf.ENV_KEYS
    c = cf.load_config(clone, run_env)
    assert c.values["price_book_keys"] == []
    assert ("price_book_keys", f"acme:{key}", "env") in c.refused
    assert orgkeys.configured(run_env).keys == ()
    lines = viewer_cli._config_refused_lines()
    assert ("config: price_book_keys = <not a list; not shown> from env: refused "
            "(provisioned config only)") in lines
    assert key not in "\n".join(lines)


def test_a_flag_never_adds_a_key(where):
    env, clone, _user, _proj = where
    c = cf.load_config(clone, env, flags={"price_book_keys": [f"acme:{GOOD}"]})
    assert c.values["price_book_keys"] == []
    assert ("price_book_keys", [f"acme:{GOOD}"], "flag") in c.refused
