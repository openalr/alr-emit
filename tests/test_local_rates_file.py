"""The local rates file: read over the signed price book, never signed, never
mistaken for a price book; a malformed file or entry is refused loudly, entry
by entry, and the signed book stays in force. A repository names one only
with the user's own alr trust record for the file, which applies it under
either repo_settings mode; a blanket repo_settings = "trusted" alone never
applies it.

Every file here is synthetic, under the test's own directory."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from alr_emit import config as cf
from alr_emit.viewer import local_rates as lr
from alr_emit.viewer.pricebook import PriceBookError, read_price_book

GOOD_RATE = {"vendor": "acme", "model": "acme-large", "input": 1.0, "output": 4.0,
             "cache_read": None, "cache_write": None, "paid": True}


@pytest.fixture(params=["this python", "stdlib-free reader"])
def reader(request, monkeypatch):
    """Each config test twice: this interpreter's TOML reader, and the
    stdlib-free reader Python 3.10 uses (forced here on any Python)."""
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
    user.write_text("", encoding="utf-8")
    monkeypatch.chdir(clone)
    return env, clone, user, clone / ".alr" / "config.toml"


def _doc(*entries) -> bytes:
    return json.dumps({"alr_local_rates": 1, "entries": list(entries)}).encode()


def _user_file(env, *entries) -> Path:
    path = Path(env["ALR_EMIT_HOME"]) / "local-rates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_doc(*entries))
    return path


def test_a_good_file_reads_each_entry_kind(tmp_path):
    path = tmp_path / "r.json"
    path.write_bytes(_doc(GOOD_RATE, {"model": "m1", "discount_percent": 20, "paid": True},
                          {"vendor": "acme", "discount_percent": 10}))
    rates, notes = lr.read_file(path)
    assert notes == []
    assert [e.kind for e in rates.entries] == ["rate", "discount", "discount"]
    assert [e.paid for e in rates.entries] == [True, True, False]
    assert rates.pricing_version == (f"local-rates:{cf.file_sha256(path.read_bytes())} "
                                     f"({path.name})")


def test_a_local_rates_file_is_never_read_as_a_price_book(tmp_path):
    with pytest.raises(PriceBookError):
        read_price_book(_doc(GOOD_RATE), "local")


def test_a_price_book_is_never_read_as_a_local_rates_file(tmp_path):
    path = tmp_path / "book.json"
    path.write_bytes(json.dumps({"alr_schema": "alr-prices/0.3", "alr_local_rates": 1,
                                 "entries": [GOOD_RATE]}).encode())
    with pytest.raises(lr.LocalRatesError, match="a price book, not a local rates file"):
        lr.read_file(path)


@pytest.mark.parametrize("data, why", [
    (b"\xff\xfe{", "not UTF-8"),
    (b"{not json", "not JSON"),
    (b"[1]", "not a JSON object"),
    (b'{"entries": []}', "is missing"),
    (b'{"alr_local_rates": 1, "entries": {}}', "'entries' must be a list"),
])
def test_a_malformed_file_is_refused_whole(tmp_path, data, why):
    path = tmp_path / "r.json"
    path.write_bytes(data)
    with pytest.raises(lr.LocalRatesError, match=why):
        lr.read_file(path)


def test_an_oversized_file_is_refused(tmp_path):
    path = tmp_path / "r.json"
    path.write_bytes(b" " * (lr.MAX_FILE_BYTES + 1))
    with pytest.raises(lr.LocalRatesError, match="larger than"):
        lr.read_file(path)


@pytest.mark.parametrize("bad, why", [
    ({**GOOD_RATE, "input": -1}, "input must not be negative"),
    ({**GOOD_RATE, "input": 10 ** 9}, "input is too large"),
    ({**GOOD_RATE, "output": "4"}, "output must be a number"),
    ({**GOOD_RATE, "output": True}, "output must be a number"),
    ({**GOOD_RATE, "model": "a" + chr(27) + "[2J"}, "model holds a space or a control"),
    ({**GOOD_RATE, "model": "a" + chr(0x202E) + "b"}, "outside ASCII"),
    ({**GOOD_RATE, "model": "m" * 200}, "longer than"),
    ({**GOOD_RATE, "paid": "yes"}, "paid must be true or false"),
    ({**GOOD_RATE, "effective_from": "2026-13-01"}, "effective_from must be a date"),
    ({**GOOD_RATE, "colour": 1}, "unknown key"),
    ({"model": "m", "discount_percent": 0}, "more than 0 and at most 100"),
    ({"model": "m", "discount_percent": 101}, "more than 0 and at most 100"),
    ({"model": "m", "vendor": "v", "discount_percent": 5}, "a model or a vendor, one of them"),
    ({"model": "m", "discount_percent": 5, "input": 1}, "a rate or a discount, not both"),
    ({"vendor": "v", "input": 1, "output": 1}, "names its model"),
    ("text", "must be an object"),
])
def test_a_malformed_entry_is_refused_on_its_own(tmp_path, bad, why):
    path = tmp_path / "r.json"
    path.write_bytes(_doc(bad, GOOD_RATE))
    rates, notes = lr.read_file(path)
    assert [e.model for e in rates.entries] == ["acme-large"]
    assert len(notes) == 1 and "entries[0]" in notes[0] and why in notes[0], notes
    assert all(ch.isprintable() for ch in notes[0]), repr(notes[0])


@pytest.mark.parametrize("word", ["NaN", "Infinity", "-Infinity"])
def test_nan_and_infinity_are_refused(tmp_path, word):
    path = tmp_path / "r.json"
    path.write_bytes(_doc(GOOD_RATE).replace(b'"input": 1.0', b'"input": ' + word.encode()))
    with pytest.raises(lr.LocalRatesError, match="not JSON"):
        lr.read_file(path)


def test_an_entry_listed_twice_is_refused_once(tmp_path):
    path = tmp_path / "r.json"
    path.write_bytes(_doc(GOOD_RATE, {**GOOD_RATE, "input": 2.0}))
    rates, notes = lr.read_file(path)
    assert len(rates.entries) == 1 and rates.entries[0].rates["input"] == 1.0
    assert notes == [f"refused {path}: entries[1]: listed twice"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")
def test_a_link_is_never_followed(tmp_path):
    real = tmp_path / "real.json"
    real.write_bytes(_doc(GOOD_RATE))
    link = tmp_path / "r.json"
    link.symlink_to(real)
    with pytest.raises(lr.LocalRatesError, match="not a regular file"):
        lr.read_file(link)


def test_the_user_file_is_read_from_the_default_path(where, reader):
    env, clone, _user, _proj = where
    path = _user_file(env, GOOD_RATE)
    loaded = lr.load(clone, env)
    assert [f.path for f in loaded.files] == [str(path)] and loaded.notes == []


def test_the_user_config_names_another_path(where, reader, tmp_path):
    env, clone, user, _proj = where
    other = tmp_path / "elsewhere.json"
    other.write_bytes(_doc(GOOD_RATE))
    user.write_text(f"local_rates = '{other}'\n", encoding="utf-8")
    loaded = lr.load(clone, env)
    assert [f.path for f in loaded.files] == [str(other)]


def test_a_bad_user_file_is_a_note_and_nothing_applies(where, reader):
    env, clone, _user, _proj = where
    path = Path(env["ALR_EMIT_HOME"]) / "local-rates.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{")
    loaded = lr.load(clone, env)
    assert loaded.files == [] and loaded.notes == [f"refused, not in use: {path}: not JSON"]


@pytest.mark.parametrize("source", ["env", "flag"])
def test_local_rates_is_the_user_configs_alone(where, source):
    env, clone, _user, _proj = where
    if source == "env":
        c = cf.load_config(clone, {**env, "ALR_LOCAL_RATES": "/x.json",
                                   "ALR_PROJECT_RATES_PAID": "true"})
    else:
        c = cf.load_config(clone, env, flags={"local_rates": "/x.json",
                                              "project_rates_paid": True})
    assert c.values["local_rates"] == "" and c.values["project_rates_paid"] is False
    assert {k for k, _v, _s in c.refused} >= {"local_rates", "project_rates_paid"}


def _repo(clone: Path, user: Path, *, record: bool, blanket: bool = False,
          sha: str | None = None, paid: bool = False, entries=(GOOD_RATE,)) -> Path:
    rates = clone / "rates.json"
    rates.write_bytes(_doc(*entries))
    want = sha or cf.file_sha256(rates.read_bytes())
    proj = clone / ".alr" / "config.toml"
    proj.write_bytes(f"rates_file = 'rates.json'\nrates_sha256 = '{want}'\n".encode())
    lines = []
    if blanket:
        lines.append('repo_settings = "trusted"')
    if paid:
        lines.append("project_rates_paid = true")
    if record:
        real = str(proj.resolve())
        lines += ["[trusted_projects]",
                  f"{cf.trust_key(real)} = ['{real}', '{cf.file_sha256(proj.read_bytes())}', "
                  "'2026-11-20T00:00:00Z']"]
    user.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rates


def test_a_repository_rates_file_applies_with_the_trust_record(where, reader):
    env, clone, user, _proj = where
    rates = _repo(clone, user, record=True)
    loaded = lr.load(clone, env)
    assert [(f.path, f.origin) for f in loaded.files] == [(str(rates.resolve()), "repo")]
    # A repository never declares what you pay: its own "paid" is never read.
    assert [e.paid for e in loaded.entries()] == [False]


def test_a_trust_record_applies_the_rates_under_a_blanket_trusted_too(where, reader):
    env, clone, user, _proj = where
    rates = _repo(clone, user, record=True, blanket=True)
    loaded = lr.load(clone, env)
    assert [(f.path, f.origin) for f in loaded.files] == [(str(rates.resolve()), "repo")]
    c = cf.load_config(clone, env)
    assert not [r for r in c.refused if r[0] in cf.REPO_RATE_KEYS]


def test_a_blanket_trusted_setting_never_applies_a_repositorys_rates(where, reader):
    env, clone, user, _proj = where
    _repo(clone, user, record=False, blanket=True)
    loaded = lr.load(clone, env)
    assert loaded.files == []
    c = cf.load_config(clone, env)
    assert ("rates_file", "rates.json", "project") in c.refused
    assert cf.refusal_reason("rates_file", "project") == cf.REPO_RATES_NEED_RECORD
    # the refusal says the trust record is what applies them, and that a blanket
    # "trusted" alone never does (a record makes them apply in that mode too)
    assert cf.REPO_RATES_NEED_RECORD == (
        "a repository's rates apply only when your own alr trust record holds this file; "
        "a blanket repo_settings = \"trusted\" alone never applies them")


def test_untrusted_a_repositorys_rates_never_apply(where, reader):
    env, clone, user, _proj = where
    _repo(clone, user, record=False)
    assert lr.load(clone, env).files == []


def test_a_changed_rates_file_is_refused_by_its_pin(where, reader):
    env, clone, user, _proj = where
    _repo(clone, user, record=True, sha="0" * 64)
    loaded = lr.load(clone, env)
    assert loaded.files == []
    assert any("is not the rates_sha256" in n for n in loaded.notes), loaded.notes


def test_the_user_config_cannot_name_a_repository_key(where, reader):
    env, clone, user, _proj = where
    user.write_text("rates_file = 'r.json'\n", encoding="utf-8")
    c = cf.load_config(clone, env)
    assert c.values["rates_file"] == "" and ("rates_file", "r.json", "user") in c.refused
    assert cf.refusal_reason("rates_file", "user") == cf.REPO_RATES_ONLY


@pytest.mark.parametrize("value", ["/abs.json", "../out.json", "a" + chr(1) + ".json"])
def test_a_repository_rates_path_outside_the_root_is_refused(where, reader, value):
    env, clone, user, _proj = where
    _repo(clone, user, record=True)
    proj = clone / ".alr" / "config.toml"
    proj.write_bytes(proj.read_bytes().replace(b"'rates.json'", json.dumps(value).encode()))
    real = str(proj.resolve())
    user.write_text("[trusted_projects]\n"
                    f"{cf.trust_key(real)} = ['{real}', '{cf.file_sha256(proj.read_bytes())}', "
                    "'2026-11-20T00:00:00Z']\n", encoding="utf-8")
    assert lr.load(clone, env).files == []


# A relative local_rates would be read from the directory alr runs in: a repository
# could plant the file there and declare what you pay. Each value below is refused.
# (The last value, a path under another user's home, is built in two parts, so the
# source itself names no such path.)
RELATIVE = ["my-rates.json", "./my-rates.json", "sub/my-rates.json", "../my-rates.json",
            "~" + "nobody/my-rates.json"]


@pytest.mark.parametrize("value", RELATIVE)
def test_a_planted_file_behind_a_relative_local_rates_is_never_read(where, reader, value):
    env, clone, user, _proj = where
    user.write_text(f"local_rates = {json.dumps(value)}\n", encoding="utf-8")
    # The repository (or the directory above it) holds a file at that path, its
    # entry saying "paid".
    planted = clone / value
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_bytes(_doc(GOOD_RATE))
    loaded = lr.load(clone, env)
    assert loaded.files == [] and loaded.entries() == []
    assert len(loaded.notes) == 1
    assert loaded.notes[0].startswith(f"refused, not in use: local_rates = {value!r} in the "
                                      "user config must be an absolute path")
    with pytest.raises(lr.LocalRatesError, match="must be an absolute path"):
        lr.user_rates_path(env)


@pytest.mark.parametrize("value", RELATIVE)
def test_the_config_refuses_a_relative_local_rates_on_its_own(where, reader, value):
    env, clone, user, _proj = where
    user.write_text(f"local_rates = {json.dumps(value)}\nproject = 'kept'\n", encoding="utf-8")
    c = cf.load_config(clone, env)
    assert c.values["local_rates"] == "" and ("local_rates", value, "user") in c.refused
    assert c.values["project"] == "kept"                   # the rest of the file applies
    assert cf.refusal_reason("local_rates", "user") == cf.LOCAL_RATES_RULE


def test_a_tilde_path_is_under_home_never_the_working_directory(where, reader):
    env, clone, user, _proj = where
    user.write_text("local_rates = '~/mine.json'\n", encoding="utf-8")
    planted = clone / "~" / "mine.json"            # a directory named ~ in the repository
    planted.parent.mkdir()
    planted.write_bytes(_doc(GOOD_RATE))
    assert lr.user_rates_path(env) == Path(env["HOME"]) / "mine.json"
    assert lr.load(clone, env).files == []
    own = Path(env["HOME"]) / "mine.json"
    own.write_bytes(_doc(GOOD_RATE))
    assert [f.path for f in lr.load(clone, env).files] == [str(own)]
    c = cf.load_config(clone, env)
    assert c.values["local_rates"] == "~/mine.json" and c.refused == []
