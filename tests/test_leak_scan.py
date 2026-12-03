"""tools/leak_scan.py: what it catches, what it lets pass, and the fixtures at zero hits.

Secret-shaped strings are assembled at run time from harmless parts, so
this file never holds one as a literal.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest
from capture_support import needs_real_captures

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("leak_scan", PACKAGE_ROOT / "tools" / "leak_scan.py")
leak_scan = importlib.util.module_from_spec(_spec)
sys.modules["leak_scan"] = leak_scan
_spec.loader.exec_module(leak_scan)


def key(prefix: str, n: int = 32, alphabet: str = "Ab3") -> str:
    return prefix + (alphabet * n)[:n]


def rules_hit(text: str, name: str = "capture.txt", tmp: Path | None = None, **kw) -> set[str]:
    path = tmp / name
    path.write_text(text, encoding="utf-8")
    report = leak_scan.scan([path], root=tmp, **kw)
    return {h.rule for h in report.hits}


SEEDED = {
    "fs.home-posix": "/" + "home/alice/project",
    "fs.home-windows": "C:" + "\\\\Users\\\\alice\\\\x",
    "fs.tilde-user": "see ~" + "alice/notes",
    "secret.anthropic": key("sk-" + "ant-" + "api03-"),
    "secret.openai-style": key("sk-" + "proj"),
    "secret.xai": key("xai" + "-"),
    "secret.github": key("gh" + "p_", 36),
    "secret.aws": "AK" + "IA" + "ABCDEFGHIJ234567",
    "secret.slack": key("xo" + "xb-", 24, "1a-"),
    "secret.jwt": "ey" + "JhbGciOi" + "Jx." + "ey" + "JzdWIiOi" + "Jx.c2lnbmF0dXJl",
    "secret.private-key": "-----BEGIN " + "RSA PRIVATE" + " KEY-----",
    "secret.bearer": "Authorization: Bear" + "er " + key("tok", 24),
    "secret.assignment": '"api' + '_key": "' + "s3cretvalue99" + '"',
    "net.email": "mail " + "someone" + "@" + "example" + ".net",
    "net.ipv4": "host " + ".".join(["10", "1", "2", "3"]),
    "net.ipv6": "addr fe80:" + "0:0:0:1ff:fe23:4567:890a",
    "net.private-host": "ssh build01." + "corp" + " now",
    "net.url-host": "see https://" + "intranet.acme-co" + ".net/page",
    "net.bare-host": "ask " + "intranet.acme-co" + ".net for the feed",
}


# A host name with no scheme (a bare host): each is a hit.
@pytest.mark.parametrize("text,host", [
    ("Ask intranet.acme-co" + ".net for the feed.", "intranet.acme-co" + ".net"),
    ("Mirror: github.com" + ".evil.net", "github.com" + ".evil.net"),       # a look-alike suffix
    ("See sub.claude" + ".ai for more.", "sub.claude" + ".ai"),                # a public host's subdomain
    ("Upload to Files.Contoso" + ".CO now.", "files.contoso" + ".co"),         # case
    ("build01.corpdev" + ".com", "build01.corpdev" + ".com"),
])
def test_a_bare_host_is_a_hit(tmp_path, text, host):
    path = tmp_path / "c.txt"
    path.write_text(text + "\n", encoding="utf-8")
    report = leak_scan.scan([path], root=tmp_path)
    assert [(h.rule, h.match) for h in report.hits] == [("net.bare-host", host)]


def test_a_bare_host_in_a_json_value_is_a_hit(tmp_path):
    line = json.dumps({"host": "build01.corpdev" + ".com"}).replace(".", "\\u002e")
    assert "net.bare-host" in rules_hit(line + "\n", name="c.jsonl", tmp=tmp_path)


@pytest.mark.parametrize("text", [
    "Read github.com, openalr.org and api.anthropic.com.",   # public hosts, exact
    "See https://intranet-free.example.com/x for it.",       # a URL host is the URL rule's
    "Under build01.example.com or api.example.org.",         # example.* hosts
    "Files: README.md, alr_emit/kit.py, pricebook.json, a.b.c, setup.cfg",
    "Version 1.2.3 and section 4.5.io-ish",
    "mail someone" + "@" + "example" + ".net",               # an address is the email rule's
])
def test_public_hosts_and_non_hosts_are_not_bare_host_hits(tmp_path, text):
    assert "net.bare-host" not in rules_hit(text, tmp=tmp_path)


@pytest.mark.parametrize("rule", sorted(SEEDED))
def test_each_rule_catches_its_seed(tmp_path, rule):
    assert rule in rules_hit(SEEDED[rule], tmp=tmp_path)


@pytest.mark.parametrize("text", [
    "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",                       # a UUID
    "e577379e7175d2c800d4dcd2611840906703beb3111231d2b124a643b20188ae",   # a sha256
    "msg_01ABCDEFGHJKLMNPQRSTUVWX",                               # a message id
    "read settings.local.json first",                             # a file name
    "https://api.example.invalid/v1 and https://json-schema.org/x",
    "Path.home() / '.alr-emit'",                                  # code
    "version 1.2.3 of the tool",
    '"api_key": "***"', '"token": "<redacted>"', '"password": "${SECRET}"',
    "a sk-short key",
])
def test_near_misses_pass(tmp_path, text):
    assert rules_hit(text, tmp=tmp_path) == set()


def test_secret_output_shows_at_most_four_characters(tmp_path):
    secret = key("sk-" + "ant-" + "api03-")
    path = tmp_path / "c.txt"
    path.write_text(secret, encoding="utf-8")
    out = io.StringIO()
    assert leak_scan.main([str(path), "--root", str(tmp_path), "--json"], out=out) == 1
    text = out.getvalue()
    assert secret not in text and secret[:5] not in text
    assert f"{secret[:4]}…({len(secret)} chars)" in text


def test_json_escaped_values_are_caught(tmp_path):
    escaped = json.dumps({"path": "/" + "home/alice/x"}).replace("/", "\\/")
    assert "fs.home-posix" in rules_hit(escaped + "\n", name="c.jsonl", tmp=tmp_path)


def test_identity_terms_are_whole_word_and_never_written(tmp_path):
    hits = rules_hit("built on Zephyrbox by zephyrbox-ci, not zephyrboxes", tmp=tmp_path,
                     identity_terms=["zephyrbox"])
    assert hits == {"id.term"}
    path = tmp_path / "capture.txt"
    report = leak_scan.scan([path], root=tmp_path, identity_terms=["zephyrbox"])
    assert sorted(h.match.lower() for h in report.hits) == ["zephyrbox", "zephyrbox"]
    assert [p.name for p in tmp_path.iterdir()] == ["capture.txt"]     # nothing stored


def test_identity_from_env_reads_user_and_host(monkeypatch):
    monkeypatch.setattr(leak_scan.getpass, "getuser", lambda: "alice")
    monkeypatch.setattr(leak_scan.platform, "node", lambda: "build01.example" + ".net")
    terms = leak_scan.identity_from_env()
    assert "alice" in terms and "build01.example" + ".net" in terms and "build01" in terms


def test_allowlist_is_exact(tmp_path):
    rel = "fixtures/claude-code/hook-event-stop.json"
    allowed_text = "/" + "home/user"
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_text(f'{{"cwd": "{allowed_text}"}}\n', encoding="utf-8")
    other = tmp_path / "fixtures" / "other.json"
    other.write_text(f'{{"cwd": "{allowed_text}"}}\n', encoding="utf-8")
    report = leak_scan.scan([tmp_path / "fixtures"], root=tmp_path)
    assert [h.path for h in report.hits] == ["fixtures/other.json"]     # another file: not covered
    assert report.allowlisted >= 1


def test_allowlist_holds_digests_not_texts():
    for path, rule, digest, line, why in leak_scan.ALLOWLIST:
        assert len(digest) == 16 and all(c in "0123456789abcdef" for c in digest), path
        assert rule in {r for r, *_ in leak_scan.RULES} and why


def test_public_hosts_are_versioned():
    assert leak_scan.PUBLIC_HOSTS_AS_OF == "2026-11-27"      # the date of the last host added
    assert all(reason for reason in leak_scan.PUBLIC_HOSTS.values())


def test_usage_errors_exit_2(tmp_path, capsys):
    assert leak_scan.main([str(tmp_path / "missing")]) == 2


@needs_real_captures
def test_committed_fixtures_and_docs_are_clean():
    """The gate: every committed fixture and the package docs, zero hits after the allowlist."""
    report = leak_scan.scan([PACKAGE_ROOT / "fixtures", PACKAGE_ROOT / "README.md", PACKAGE_ROOT / "MANUAL.md",
                             PACKAGE_ROOT / "kit" / "TRY.md"], root=PACKAGE_ROOT)
    assert report.hits == [], "\n".join(h.render() for h in report.hits)
    # Every file is scanned (none skipped as binary), whatever fixtures land
    # from other branches; the allowlisted count moves only deliberately.
    fixture_files = [p for p in (PACKAGE_ROOT / "fixtures").rglob("*") if p.is_file()
                     and "__pycache__" not in p.parts]
    expected_files = len(fixture_files) + 3
    assert report.summary() == (
        f"leak scan: CLEAN — {expected_files} files; rules v4, public hosts as of 2026-11-27; "
        "7 allowlisted, 0 binary skipped")  # 7 = 5 + the vendor no-reply line in the real interactive capture (2 files)


# Text is decided by content, not by extension: a file is binary only when a
# NUL byte is in its first 4 KiB. The shipped .js and .css are text.
_INTERNAL = "ci-runner07." + "inter" + "nal"           # an internal host, from fragments
_ID_TERM = "zeph" + "yrbox"


@pytest.mark.parametrize("name,text", [
    ("static/app.js", "const feed = '" + _INTERNAL + "'; // " + _ID_TERM + "\n"),
    ("static/app.css", "/* " + _ID_TERM + " */ .x { background: url(//" + _INTERNAL + "/a.png); }\n"),
    ("static/app.mjs", "export const h = '" + _INTERNAL + "'; // " + _ID_TERM + "\n"),
    ("static/page.svg", "<svg><!-- " + _INTERNAL + " " + _ID_TERM + " --></svg>\n"),
    ("static/Makefile.in", "HOST = " + _INTERNAL + "  # " + _ID_TERM + "\n"),
], ids=["js", "css", "mjs", "svg", "no-known-suffix"])
def test_an_internal_name_in_any_text_file_is_a_hit(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    report = leak_scan.scan([tmp_path / "static"], root=tmp_path, identity_terms=[_ID_TERM])
    assert {h.rule for h in report.hits} == {"net.private-host", "id.term"}, report.summary()
    assert (report.files, report.skipped_binary) == (1, 0)


@pytest.mark.parametrize("name,text", [
    ("static/app.js", "const feed = '/api/feed'; // the dashboard\n"),
    ("static/app.css", ".x { color: #333; background: url(img/a.png); }\n"),
], ids=["js", "css"])
def test_a_clean_js_or_css_file_is_scanned_and_passes(tmp_path, name, text):
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    report = leak_scan.scan([path], root=tmp_path, identity_terms=[_ID_TERM])
    assert report.hits == [] and (report.files, report.skipped_binary) == (1, 0)


@pytest.mark.parametrize("name", ["static/app.css", "capture.txt", "static/page.svg", "blob.bin"])
def test_a_nul_byte_makes_a_file_that_cannot_run_binary(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00" + ("x = '" + _INTERNAL + "'\n").encode())
    report = leak_scan.scan([path], root=tmp_path)
    assert report.hits == [] and (report.files, report.skipped_binary) == (0, 1)


# The window is the first 4096 bytes: a NUL at the last byte inside it makes
# the file binary, and a NUL one byte past it leaves the file text.
@pytest.mark.parametrize("offset,binary", [(4095, True), (4096, False)], ids=["inside", "past"])
def test_only_a_nul_in_the_first_4_kib_makes_a_file_binary(tmp_path, offset, binary):
    path = tmp_path / "static" / "app.css"
    path.parent.mkdir(parents=True)
    head = ("const feed = '" + _INTERNAL + "';\n").encode()
    path.write_bytes(head + b"/" * (offset - len(head)) + b"\x00\n")
    report = leak_scan.scan([path], root=tmp_path)
    if binary:
        assert report.hits == [] and (report.files, report.skipped_binary) == (0, 1)
    else:
        assert {h.rule for h in report.hits} == {"net.private-host"}, report.summary()
        assert (report.files, report.skipped_binary) == (1, 0)


# A file that can run is ALWAYS text: a runnable suffix (any case) or a "#!"
# first line. One NUL anywhere in it, even first, must not hide the rest.
@pytest.mark.parametrize("name,head", [
    ("static/app.js", b""), ("static/app.mjs", b""), ("tools/x.py", b""), ("tools/x.sh", b""),
    ("tools/x.bash", b""), ("tools/x.ps1", b""), ("src/x.ts", b""), ("static/APP.JS", b""),
    ("tools/run-me", b"#!/bin/sh\n"),
], ids=["js", "mjs", "py", "sh", "bash", "ps1", "ts", "upper-case", "shebang"])
def test_a_nul_byte_never_makes_a_runnable_file_binary(tmp_path, name, head):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + b"\x00" + ("x = '" + _INTERNAL + "'\n").encode())
    report = leak_scan.scan([path], root=tmp_path)
    # scanned, and refused as well: a runnable file that still holds a NUL cannot be read in full
    assert [h.rule for h in report.hits] == [UNSCANNABLE, "net.private-host"], report.summary()
    assert (report.files, report.skipped_binary) == (1, 0)


def test_the_classifier_reads_a_runnable_file_with_a_nul_as_text():
    raw = b"// \x00\n" + ("const s = 'a" + chr(0x202E) + "b';\n").encode("utf-8")
    assert leak_scan.is_binary(raw, "static/app.css") and leak_scan.as_text(raw, "x.css") is None
    assert not leak_scan.is_binary(raw, "static/app.js")
    assert leak_scan.as_text(raw, "static/app.js") == raw.decode("utf-8")
    assert not leak_scan.is_binary(b"#!/usr/bin/env node\n\x00", "tools/run-me")


# A session's .tags file (one tag per line, written by the tag hooks) is a
# capture like any other: it is scanned, never skipped, and a tag that names
# a host or a person is a hit.
TAGS_FIXTURE = PACKAGE_ROOT / "fixtures" / "older-layouts" / "first-release" / "userdir" / ".alr-emit" / \
    "sessions" / "claude-code" / "older-tags-1.tags"


def test_a_tags_file_is_scanned(tmp_path):
    path = tmp_path / "sessions" / "claude-code" / "s1.tags"
    path.parent.mkdir(parents=True)
    path.write_text("project:alpha\nhost:" + _INTERNAL + "\nowner:" + _ID_TERM + "\n", encoding="utf-8")
    report = leak_scan.scan([tmp_path / "sessions"], root=tmp_path, identity_terms=[_ID_TERM])
    assert [(h.path, h.line, h.rule) for h in report.hits] == [
        ("sessions/claude-code/s1.tags", 2, "net.private-host"), ("sessions/claude-code/s1.tags", 3, "id.term")]
    assert (report.files, report.skipped_binary) == (1, 0)


def test_the_shipped_tags_fixture_is_scanned_as_text():
    assert TAGS_FIXTURE.is_file()
    report = leak_scan.scan([TAGS_FIXTURE], root=PACKAGE_ROOT)
    assert (report.files, report.skipped_binary, report.hits) == (1, 0, [])


# Names reserved for documentation and testing (RFC 2606, RFC 6761):
# example.com, example.net, example.org and every name under them, and every
# name under the .example, .test and .invalid top-level domains. They name no
# real machine, so they are documentation, never a host hit. Nothing else is:
# a name that only contains one, or a look-alike, stays a hit.
_NET = ".n" + "et"
_WEB = "https:" + "//"                  # the plants are built from parts so this file is not a hit


@pytest.mark.parametrize("text", [
    "fetch " + _WEB + "api.example" + _NET + "/v1 now",
    "fetch " + _WEB + "example" + _NET + " now",
    "fetch " + _WEB + "build01.example.com/x and " + _WEB + "example.org/y",
    "fetch " + _WEB + "ci.acme.example/x now",
    "fetch " + _WEB + "runner.test:8080/x now",
    "fetch " + _WEB + "api.prices.invalid/x now",
    "mirror at docs.example" + _NET + " today",
], ids=["under-example-net", "example-net", "example-com-org", "dot-example", "dot-test", "dot-invalid",
        "bare-example-net"])
def test_reserved_documentation_names_are_not_host_hits(tmp_path, text):
    assert rules_hit(text, tmp=tmp_path) & {"net.url-host", "net.bare-host"} == set()


@pytest.mark.parametrize("text, rule", [
    ("fetch " + _WEB + "example" + _NET + ".acme-co" + ".com/x", "net.url-host"),   # contains, does not end in
    ("fetch " + _WEB + "notexample" + ".com/x", "net.url-host"),
    ("fetch " + _WEB + "example" + ".co/x", "net.url-host"),
    ("fetch " + _WEB + "runner" + ".testing/x", "net.url-host"),
    ("fetch " + _WEB + "invalid" + ".com/x", "net.url-host"),
    ("fetch " + _WEB + "test.example-co" + ".com/x", "net.url-host"),
    ("mirror at example.com.acme-co" + _NET + " today", "net.bare-host"),
], ids=["prefix", "look-alike", "other-tld", "testing", "invalid-as-label", "test-as-label", "bare-prefix"])
def test_a_name_that_only_looks_reserved_is_still_a_hit(tmp_path, text, rule):
    assert rule in rules_hit(text, tmp=tmp_path)


def test_the_reserved_names_are_exactly_the_rfc_ones():
    assert leak_scan.RESERVED_DOC_DOMAINS == ("example.com", "example" + _NET, "example.org")
    assert leak_scan.RESERVED_DOC_TLDS == ("example", "test", "invalid")


# Lines are numbered by newline only. str.splitlines() also breaks on CR,
# FF, VT, the file/group/record separators, NEL, U+2028 and U+2029, which
# would push every later hit's line number past the line an editor shows.
_BREAKERS = ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("sep", _BREAKERS, ids=[f"U+{ord(c):04X}" for c in _BREAKERS])
def test_lines_are_numbered_by_newline_only(tmp_path, sep):
    path = tmp_path / "capture.txt"
    path.write_text("a" + sep + "b" + sep + "c\nhost " + _INTERNAL + "\nx" + sep + _INTERNAL + "\n",
                    encoding="utf-8", newline="")
    report = leak_scan.scan([path], root=tmp_path)
    assert [(h.line, h.rule) for h in report.hits] == [(2, "net.private-host"), (3, "net.private-host")]


# A UTF-16 or UTF-32 file with a byte-order mark is decoded by that mark, so
# its content is scanned, runnable or not. A runnable file that still holds a
# NUL after decoding (no mark, or a mark its bytes do not fit) is refused as
# unscannable: a hit on line 0, never skipped and never clean.
UNSCANNABLE = "file.unscannable"
_PS1 = "# deploy\n$u = '" + _INTERNAL + "'  # a" + chr(0x202E) + "b\n"
_BOMS = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff",
         "utf-32-le": b"\xff\xfe\x00\x00", "utf-32-be": b"\x00\x00\xfe\xff"}


@pytest.mark.parametrize("codec", sorted(_BOMS))
@pytest.mark.parametrize("name", ["deploy.ps1", "static/app.js", "notes.txt"])
def test_a_file_with_a_utf16_or_utf32_mark_is_decoded_and_scanned(tmp_path, codec, name):
    raw = _BOMS[codec] + _PS1.encode(codec)
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    assert path.read_bytes() == raw and len(raw) == len(_BOMS[codec]) + len(_PS1.encode(codec))
    assert leak_scan.as_text(raw, name) == _PS1
    report = leak_scan.scan([path], root=tmp_path)
    assert [(h.line, h.rule, h.match) for h in report.hits] == [(2, "net.private-host", _INTERNAL)]
    assert (report.files, report.skipped_binary) == (1, 0)


@pytest.mark.parametrize("raw", [
    ("const u = '" + _INTERNAL + "';\n").encode("utf-16-le"),                   # no mark
    ("const u = '" + _INTERNAL + "';\n").encode("utf-32-be"),                   # no mark
    b"\xff\xfe" + ("const u = '" + _INTERNAL + "';\n").encode("utf-16-le") + b"\x00",  # odd length
    b"\xfe\xff" + "a".encode("utf-16-be") + b"\xd8\x00\x00\x41",                # lone surrogate
], ids=["utf16-no-mark", "utf32-no-mark", "mark-odd-length", "mark-bad-surrogate"])
def test_a_runnable_file_that_still_holds_a_nul_is_refused_as_unscannable(tmp_path, raw):
    path = tmp_path / "static" / "app.js"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    assert path.read_bytes() == raw
    report = leak_scan.scan([path], root=tmp_path)
    assert [(h.line, h.rule) for h in report.hits if h.rule == UNSCANNABLE] == [(0, UNSCANNABLE)]
    assert (report.files, report.skipped_binary) == (1, 0)
    assert leak_scan.main([str(path)], out=io.StringIO()) == 1


def test_the_same_bytes_in_a_file_that_cannot_run_stay_binary(tmp_path):
    path = tmp_path / "blob.bin"
    path.write_bytes(("x = '" + _INTERNAL + "'\n").encode("utf-16-le"))
    report = leak_scan.scan([path], root=tmp_path)
    assert report.hits == [] and (report.files, report.skipped_binary) == (0, 1)


def test_a_forged_mark_in_front_of_a_utf8_script_does_not_hide_it(tmp_path):
    # the two bytes read as a UTF-16 mark, but the script runs as UTF-8: both views are scanned
    body = "// x\nconst u = '" + _INTERNAL + "';\n"
    raw = b"\xff\xfe" + body.encode("utf-8") + (b" " if len(body) % 2 else b"")
    assert leak_scan.decode(raw, "app.js").codec == "utf-16"
    path = tmp_path / "app.js"
    path.write_bytes(raw)
    report = leak_scan.scan([path], root=tmp_path)
    assert [(h.line, h.rule, h.match) for h in report.hits] == [(2, "net.private-host", _INTERNAL)]


# A reserved name is matched as a whole label: a host whose last label only
# ENDS in test, example or invalid, or whose name only ends in a reserved
# domain's letters, is a host like any other.
@pytest.mark.parametrize("host", [
    "ci.la" + "test", "build.con" + "test", "corp.not" + "invalid", "my.not" + "example",
    "example" + _NET + "work", "not" + "example.com", "my.not" + "example.org",
], ids=["latest", "contest", "notinvalid", "notexample-tld", "example-network", "notexample-com",
        "notexample-org"])
def test_a_label_that_only_ends_in_a_reserved_name_is_a_host_hit(tmp_path, host):
    assert not leak_scan.is_reserved_name(host)
    assert "net.url-host" in rules_hit("fetch " + _WEB + host + "/x now", tmp=tmp_path)


_RUNNABLE = [".py", ".pyw", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".sh", ".bash", ".zsh",
             ".ps1", ".psm1", ".bat", ".cmd"]


def test_the_runnable_suffixes_are_pinned():
    assert sorted(leak_scan.RUNNABLE_SUFFIXES) == sorted(_RUNNABLE)


@pytest.mark.parametrize("suffix", _RUNNABLE)
def test_every_runnable_suffix_with_a_nul_is_scanned_and_refused(tmp_path, suffix):
    path = tmp_path / ("run" + suffix.upper())
    path.write_bytes(b"\x00" + ("x = '" + _INTERNAL + "'\n").encode())
    report = leak_scan.scan([path], root=tmp_path)
    assert [h.rule for h in report.hits] == [UNSCANNABLE, "net.private-host"], report.summary()
    assert (report.files, report.skipped_binary) == (1, 0)
