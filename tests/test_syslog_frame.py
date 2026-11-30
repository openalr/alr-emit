"""The syslog frame builder: exact bytes over fixed inputs (RFC 5424, RFC 6587 3.4.1)."""

from __future__ import annotations

import json

import pytest

from alr_emit import syslog_frame as sf

RECORD = (
    b'{"alr_schema":"alr/0.1","alr_id":"a1","request_id":"r1","agent_id":"x",'
    b'"emitted_at":"2026-03-04T05:06:08Z","finished_at":"2026-03-04T05:06:07.250Z"}'
)


def test_golden_frame_for_a_record():
    message = sf.build_message(RECORD + b"\n")
    assert message == b"<14>1 2026-03-04T05:06:07.25Z - alr - alr - " + RECORD
    framed = sf.frame(message)
    assert framed == str(len(message)).encode("ascii") + b" " + message


def test_golden_frame_other_facility_and_hostname():
    message = sf.build_message(RECORD, facility=23, hostname="host-1.example")
    assert message.startswith(b"<190>1 2026-03-04T05:06:07.25Z host-1.example alr - alr - {")
    assert message.endswith(RECORD)


def test_msg_is_the_line_bytes_exactly_and_has_no_bom():
    line = b'{ "alr_schema" : "alr/0.1",\t"k":"v"  }'   # odd spacing is kept as written
    message = sf.build_message(line + b"\r\n")
    body = message.split(b" ", 7)[7]
    assert body == line
    assert b"\xef\xbb\xbf" not in message
    assert isinstance(json.loads(body.decode("utf-8")), dict)


def test_non_ascii_text_is_sent_as_the_disk_bytes_and_counted_in_octets():
    line = '{"alr_schema":"alr/0.1","note":"café 日本 \U0001F600"}'.encode("utf-8")
    message = sf.build_message(line)
    framed = sf.frame(message)
    assert framed == str(len(message)).encode() + b" " + message
    assert len(message) != len(message.decode("utf-8"))      # octets, not characters
    assert message.endswith(line)


def test_escaped_non_ascii_is_not_unescaped():
    line = b'{"alr_schema":"alr/0.1","note":"caf\\u00e9"}'
    assert sf.build_message(line).endswith(line)


def test_record_over_64_kib_is_framed_whole():
    big = json.dumps({"alr_schema": "alr/0.1", "note": "x" * 70_000}).encode("ascii")
    assert len(big) > 65_536
    message = sf.build_message(big)
    framed = sf.frame(message)
    prefix, _, rest = framed.partition(b" ")
    assert int(prefix) == len(rest) and rest.endswith(big)


@pytest.mark.parametrize("line, reason", [
    (b'{"alr_schema":"alr/0.1"', "not JSON"),
    (b'{"a":1} {"b":2}', "not JSON"),
    (b'{"a":1}x', "not JSON"),
    (b"[1,2]", "not a JSON object"),
    (b'"text"', "not a JSON object"),
    (b"42", "not a JSON object"),
    (b"null", "not a JSON object"),
    (b'{"a":NaN}', "not JSON"),
    (b'{"a":"\xff"}', "not valid UTF-8"),
    (b'\xef\xbb\xbf{"a":1}', "not JSON"),
    (b"not json at all", "not JSON"),
    (b"", "empty"),
    (b"   ", "empty"),
])
def test_a_line_that_is_not_one_object_is_refused(line, reason):
    with pytest.raises(sf.NotARecord) as caught:
        sf.build_message(line)
    assert caught.value.reason == reason


def test_an_integer_past_the_interpreters_digit_limit_is_not_called_not_json():
    import sys

    limit = getattr(sys, "get_int_max_str_digits", lambda: 0)()
    if not limit:
        pytest.skip("this Python has no limit on integer digits")
    line = b'{"alr_schema":"alr/0.1","n":' + b"7" * (limit + 1) + b"}"
    with pytest.raises(sf.NotARecord) as caught:
        sf.build_message(line)
    assert caught.value.reason == "not parseable by this reader"
    assert sys.get_int_max_str_digits() == limit                  # the limit is untouched
    assert sf.build_message(b'{"alr_schema":"alr/0.1","n":' + b"7" * limit + b"}")


def test_refusal_text_never_carries_the_content():
    secret = b'{"alr_schema":"alr/0.1","note":"PRIVATE-MARKER"'
    with pytest.raises(sf.NotARecord) as caught:
        sf.build_message(secret)
    assert b"PRIVATE-MARKER" not in str(caught.value).encode()
    assert "PRIVATE-MARKER" not in caught.value.reason


def test_record_without_a_timestamp_has_nilvalue():
    message = sf.build_message(b'{"alr_schema":"alr/0.1","alr_id":"a"}')
    assert message.startswith(b"<14>1 - - alr - alr - {")


def test_invalid_timestamp_has_nilvalue():
    for bad in ("2026-03-04 05:06:07Z", "2026-02-30T00:00:00Z", "2026-03-04T05:06:07",
                "2026-03-04T24:00:00Z", 12, None, "2026-03-04T05:06:60Z"):
        line = json.dumps({"alr_schema": "alr/0.1", "finished_at": bad}).encode()
        assert sf.build_message(line).startswith(b"<14>1 - "), bad


@pytest.mark.parametrize("given, expected", [
    ("2026-03-04T05:06:07Z", "2026-03-04T05:06:07Z"),
    ("2026-03-04t05:06:07z", "2026-03-04T05:06:07Z"),
    ("2026-03-04T05:06:07.123456789Z", "2026-03-04T05:06:07.123456Z"),
    ("2026-03-04T05:06:07.100+02:00", "2026-03-04T05:06:07.1+02:00"),
    ("2026-03-04T05:06:07-05:30", "2026-03-04T05:06:07-05:30"),
])
def test_timestamp_is_normalised_to_rfc5424_form(given, expected):
    assert sf.rfc5424_timestamp(given) == expected


def test_event_types_use_their_own_time_field():
    line = b'{"alr_schema":"alr-grade/0.1","graded_at":"2026-03-04T05:06:07Z"}'
    assert sf.build_message(line).startswith(b"<14>1 2026-03-04T05:06:07Z - alr - alr-grade - {")


def test_hostname_defaults_to_nilvalue():
    assert sf.build_message(RECORD).split(b" ")[2] == b"-"


@pytest.mark.parametrize("facility, pri", [(0, 6), (1, 14), (16, 134), (23, 190)])
def test_pri_is_facility_times_eight_plus_six(facility, pri):
    assert sf.build_message(RECORD, facility=facility).startswith(b"<%d>1 " % pri)


@pytest.mark.parametrize("facility", [-1, 24, 100, True, "1", 1.5])
def test_facility_out_of_range_is_refused(facility):
    with pytest.raises(ValueError):
        sf.build_message(RECORD, facility=facility)


def test_msgid_is_the_schema_family():
    for schema, msgid in (("alr/0.1", b"alr"), ("alr-session/0.1", b"alr-session"),
                          ("alr-tag/0.1", b"alr-tag"), ("alr-cost/12.3", b"alr-cost")):
        line = json.dumps({"alr_schema": schema}).encode()
        assert sf.build_message(line).split(b" ")[5] == msgid


def test_msgid_is_nilvalue_when_absent_unusable_or_too_long():
    for doc in ({}, {"alr_schema": 5}, {"alr_schema": ""}, {"alr_schema": "/0.1"},
                {"alr_schema": "has space/0.1"}, {"alr_schema": "café/0.1"},
                {"alr_schema": "x" * 33 + "/0.1"}):
        assert sf.build_message(json.dumps(doc).encode()).split(b" ")[5] == b"-", doc


def test_msgid_at_the_limit_is_kept():
    family = "a" * 32
    line = json.dumps({"alr_schema": family + "/0.1"}).encode()
    assert sf.build_message(line).split(b" ")[5] == family.encode()


# Every header field obeys PRINTUSASCII (33..126) and its length limit (RFC 5424 6).
@pytest.mark.parametrize("name, limit", [("HOSTNAME", 255), ("APP-NAME", 48),
                                         ("PROCID", 128), ("MSGID", 32)])
def test_header_field_limits(name, limit):
    assert sf.header_field(name, "a" * limit) == "a" * limit
    with pytest.raises(ValueError):
        sf.header_field(name, "a" * (limit + 1))


@pytest.mark.parametrize("name", ["HOSTNAME", "APP-NAME", "PROCID", "MSGID"])
@pytest.mark.parametrize("bad", ["", "a b", "a\tb", "a\nb", "café", "a\x7fb", "a\x00b"])
def test_header_field_charset(name, bad):
    with pytest.raises(ValueError):
        sf.header_field(name, bad)


def test_header_field_boundary_characters_are_allowed():
    assert sf.header_field("MSGID", "!~") == "!~"


def test_hostname_is_checked_when_given():
    assert sf.build_message(RECORD, hostname="a" * 255).split(b" ")[2] == b"a" * 255
    for bad in ("a" * 256, "has space", "café", ""):
        with pytest.raises(ValueError):
            sf.build_message(RECORD, hostname=bad)


def test_constants():
    assert sf.APP_NAME == "alr" and sf.NILVALUE == "-" and sf.VERSION == 1


# ------------------------------------------------------------------ digits and totality

ARABIC_INDIC_THREE = "٣"


def test_a_non_ascii_fraction_digit_is_not_a_timestamp_and_the_record_is_still_framed():
    line = json.dumps({"alr_schema": "alr/0.1",
                       "finished_at": f"2026-03-04T05:06:07.{ARABIC_INDIC_THREE}Z"}).encode()
    message = sf.build_message(line)
    assert message.startswith(b"<14>1 - - alr - alr - {") and message.endswith(line)


@pytest.mark.parametrize("value", [
    f"2026-03-04T05:06:07.{ARABIC_INDIC_THREE}Z",
    "٢٠٢٦-03-04T05:06:07Z",               # a year in another script
    "2026-03-04T05:06:07+٠٠:00",                   # an offset in another script
    "2026-03-04T05:06:07７Z",                            # a full-width digit
    "2026-03-04T05:06:07Z\n",                                # a trailing newline
    "2026-03-04T05:06:07.25Z\n",
    "\n2026-03-04T05:06:07Z",
])
def test_rfc3339_digits_are_ascii_and_the_whole_value_must_match(value):
    assert sf.rfc5424_timestamp(value) == sf.NILVALUE


def test_the_ascii_forms_of_those_timestamps_still_parse():
    assert sf.rfc5424_timestamp("2026-03-04T05:06:07.3Z") == "2026-03-04T05:06:07.3Z"
    assert sf.rfc5424_timestamp("2026-03-04T05:06:07+00:00") == "2026-03-04T05:06:07+00:00"


# Characters a record could hold that are digits, spaces or line breaks in some script.
_TRICKY = ["0", "9", "5", "-", ":", "T", "t", "Z", "z", ".", "+", " ", "\n", "\r", "\t",
           "٣", "०", "１", "\U0001d7ce", "²", "\u2028", "\u0085",
           "\x00", "\x7f", "\ufeff", "é", "\U0001f600", "\ud800"]
_FIELDS = ["finished_at", "graded_at", "tagged_at", "occurred_at", "alr_schema", "note"]
_FIXED_REASONS = {"empty", "not valid UTF-8", "not JSON", "not a JSON object",
                  "not parseable by this reader"}
FUZZ_SEEDS = 3000


def _fuzz_string(rnd, marker: str) -> str:
    if rnd.random() < 0.4:
        base = "2026-03-04T05:06:07.250+01:00"
        chars = list(base)
        for _ in range(rnd.randint(1, 3)):
            chars[rnd.randrange(len(chars))] = rnd.choice(_TRICKY)
        text = "".join(chars)
    else:
        text = "".join(rnd.choice(_TRICKY) for _ in range(rnd.randint(0, 40)))
    return text + marker if rnd.random() < 0.5 else marker + text


def _fuzz_value(rnd, marker: str):
    pick = rnd.random()
    if pick < 0.6:
        return _fuzz_string(rnd, marker)
    if pick < 0.7:
        return rnd.choice([None, True, False, 0, -1, 1.5, 10 ** 30])
    if pick < 0.85:
        return [_fuzz_string(rnd, marker)]
    return {"k": _fuzz_string(rnd, marker)}


def _fuzz_line(rnd, marker: str) -> bytes:
    doc = {key: _fuzz_value(rnd, marker) for key in rnd.sample(_FIELDS, rnd.randint(1, 4))}
    doc["alr_id"] = marker
    line = json.dumps(doc, ensure_ascii=rnd.random() < 0.5).encode("utf-8", "surrogatepass")
    damage = rnd.random()
    if damage < 0.15:                                   # cut short
        line = line[:rnd.randrange(len(line))]
    elif damage < 0.25:                                 # random bytes spliced in
        at = rnd.randrange(len(line) + 1)
        line = line[:at] + bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 4))) + line[at:]
    elif damage < 0.3:                                  # not an object
        line = json.dumps([marker]).encode()
    return line + rnd.choice([b"", b"\n", b"\r\n"])


def test_fuzzed_records_and_timestamps_never_raise_and_refusals_never_quote_a_record():
    import random

    framed = refused = 0
    for seed in range(FUZZ_SEEDS):
        rnd = random.Random(seed)
        marker = f"QX{seed}Q"
        line = _fuzz_line(rnd, marker)
        try:
            message = sf.build_message(line)
        except sf.NotARecord as exc:
            refused += 1
            assert exc.reason in _FIXED_REASONS, seed
            assert str(exc) == exc.reason and marker not in str(exc), seed
            continue
        except Exception as exc:                        # noqa: BLE001 - the point of the test
            pytest.fail(f"seed {seed}: {type(exc).__name__} escaped build_message")
        framed += 1
        fields = message.split(b" ", 7)
        assert all(33 <= b <= 126 for field in fields[:7] for b in field), seed
        stamp = fields[1].decode("ascii")
        assert stamp == "-" or sf.rfc5424_timestamp(stamp) == stamp, seed
        assert sf.frame(message).startswith(str(len(message)).encode() + b" ")
    for seed in range(FUZZ_SEEDS):
        rnd = random.Random(seed)
        value = _fuzz_string(rnd, "")
        stamp = sf.rfc5424_timestamp(value)
        assert stamp == "-" or all(48 <= ord(c) <= 57 or c in "-:T.Z+" for c in stamp), seed
    assert framed > FUZZ_SEEDS // 4 and refused > FUZZ_SEEDS // 20      # both paths exercised
