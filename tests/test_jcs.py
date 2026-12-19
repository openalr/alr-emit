"""RFC 8785 canonical JSON (alr_emit.jcs): the RFC's own examples, the range
rule, and the shared vectors (jcs-vectors/jcs-vectors.jsonl), which another
implementation runs too."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from alr_emit import jcs

REPO = Path(__file__).resolve().parents[1]
VECTORS = REPO / "jcs-vectors" / "jcs-vectors.jsonl"
REASONS = {jcs.NOT_JSON, jcs.DUPLICATE_KEY, jcs.INVALID_SURROGATE, jcs.OUT_OF_RANGE}


def canon(text: str) -> str:
    return jcs.canonicalize(jcs.parse_strict(text))


# RFC 8785 Appendix B: IEEE-754 bit pattern -> ECMAScript string.
APPENDIX_B = [
    ("0000000000000000", "0"),
    ("8000000000000000", "0"),
    ("0000000000000001", "5e-324"),
    ("8000000000000001", "-5e-324"),
    ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("ffefffffffffffff", "-1.7976931348623157e+308"),
    ("4340000000000000", "9007199254740992"),
    ("c340000000000000", "-9007199254740992"),
    ("4430000000000000", "295147905179352830000"),
    ("44b52d02c7e14af5", "9.999999999999997e+22"),
    ("44b52d02c7e14af6", "1e+23"),
    ("44b52d02c7e14af7", "1.0000000000000001e+23"),
    ("444b1ae4d6e2ef4e", "999999999999999700000"),
    ("444b1ae4d6e2ef4f", "999999999999999900000"),
    ("444b1ae4d6e2ef50", "1e+21"),
    ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"),
    ("3eb0c6f7a0b5ed8d", "0.000001"),
    ("41b3de4355555553", "333333333.3333332"),
    ("41b3de4355555554", "333333333.33333325"),
    ("41b3de4355555555", "333333333.3333333"),
    ("41b3de4355555556", "333333333.3333334"),
    ("41b3de4355555557", "333333333.33333343"),
    ("becbf647612f3696", "-0.0000033333333333333333"),
    ("43143ff3c1cb0959", "1424953923781206.2"),
]


@pytest.mark.parametrize("bits,expected", APPENDIX_B)
def test_appendix_b_numbers(bits, expected):
    value = struct.unpack(">d", bytes.fromhex(bits))[0]
    assert jcs.number_to_string(value) == expected      # the RFC's formatting, always
    if abs(value) <= jcs.IJSON_MAX_INT:
        assert jcs.canonicalize(value) == expected
    else:                                                # outside the I-JSON range by value
        with pytest.raises(jcs.CanonicalizationError):
            jcs.canonicalize(value)


@pytest.mark.parametrize("bits", ["7fffffffffffffff", "7ff0000000000000", "fff0000000000000"])
def test_appendix_b_nan_and_infinity_rejected(bits):
    value = struct.unpack(">d", bytes.fromhex(bits))[0]
    with pytest.raises(jcs.CanonicalizationError):
        jcs.canonicalize(value)


def test_rfc_section_3_2_2_sample():
    text = (
        '{\n  "numbers": [333333333.33333329, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],\n'
        '  "string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/",\n'
        '  "literals": [null, true, false]\n}'
    )
    expected = (
        '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
        '"string":"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
    )
    # 1E30 is outside the I-JSON range, so the sample as published is refused;
    # without it, the output is the RFC's, element for element.
    with pytest.raises(jcs.ParseError) as err:
        canon(text)
    assert err.value.kind == jcs.OUT_OF_RANGE
    assert canon(text.replace(" 1E30,", "")) == expected.replace("1e+30,", "")
    assert jcs.number_to_string(1e30) == "1e+30"


def test_rfc_section_3_2_3_sorting():
    text = (
        '{"\\u20ac": "Euro Sign", "\\r": "Carriage Return", '
        '"\\ufb33": "Hebrew Letter Dalet With Dagesh", "1": "One", '
        '"\\ud83d\\ude00": "Emoji: Grinning Face", "\\u0080": "Control", '
        '"\\u00f6": "Latin Small Letter O With Diaeresis"}'
    )
    values = list(json.loads(canon(text)).values())
    assert values == [
        "Carriage Return", "One", "Control", "Latin Small Letter O With Diaeresis",
        "Euro Sign", "Emoji: Grinning Face", "Hebrew Letter Dalet With Dagesh",
    ]


@pytest.mark.parametrize("text,expected", [
    ("1.0", "1"), ("-0", "0"), ("-0.0", "0"), ("1e-7", "1e-7"), ("0.1", "0.1"),
    ("9007199254740991.0", "9007199254740991"), ("900719925474099.1e1", "9007199254740991"),
    ("0.30000000000000004", "0.30000000000000004"), ("1.9589796999999995", "1.9589796999999995"),
    ("1.9589797", "1.9589797"), ("9007199254740991", "9007199254740991"),
    ("-9007199254740991", "-9007199254740991"), ("1E400000", None),
])
def test_numbers(text, expected):
    if expected is None:
        with pytest.raises(jcs.ParseError):
            canon(text)
    else:
        assert canon(text) == expected


def test_sum_of_floats_is_canonicalized_like_any_number():
    assert jcs.canonicalize(0.1 + 0.2) == "0.30000000000000004"


def test_no_money_tolerance():
    assert canon('{"cost_usd": 1.9589796999999995}') != canon('{"cost_usd": 1.9589797}')


OUT_OF_RANGE_TEXTS = [
    "1e16", "10000000000000000", "10000000000000000.0", "9007199254740992",
    "9007199254740992.0", "1e300", "-1e16", "-10000000000000000", "-9007199254740992",
    "-9007199254740992.0", "-1e300", "9007199254740991.5", "-9007199254740991.0000001",
    "90071992547409920e-1", "12345678901234567890", "1E400000", "1" * 5000,
    "1e1000000", "-1e1000000", "1.5e1000000", "1e999999999999999999",
    "-1e999999999999999999", "1e" + "9" * 40, "0.0001e1000000",
    "9007199254740991.00000000000000001",
    "-9007199254740991.00000000000000001",
    "9007199254740991." + "0" * 60 + "1",
    "9007199254740991" + "0" * 40 + "1e-41",
    "0.9007199254740991" + "0" * 40 + "1e16",
    "9007199254740992." + "0" * 60,
    "9007199254740991.9", "9007199254740991.4",      # out by exact value, whatever the double
]


@pytest.mark.parametrize("text", OUT_OF_RANGE_TEXTS, ids=lambda t: t[:30])
def test_numbers_outside_ijson_by_value_rejected_never_rounded(text):
    for form in (text, '{"a": [%s]}' % text):
        with pytest.raises(jcs.ParseError) as err:
            jcs.parse_strict(form)
        assert err.value.kind == jcs.OUT_OF_RANGE


@pytest.mark.parametrize("text,expected", [
    ("9007199254740991", "9007199254740991"), ("-9007199254740991", "-9007199254740991"),
    ("9007199254740991.0", "9007199254740991"), ("-9007199254740991.0", "-9007199254740991"),
    ("9.007199254740991e15", "9007199254740991"),
    ("0.1", "0.1"), ("1.9589797", "1.9589797"), ("1e-7", "1e-7"), ("-1e-7", "-1e-7"),
    ("1e-400", "0"),
    ("1e-1000000", "0"), ("-1e-1000000", "0"), ("1e-999999999999999999", "0"),
    ("1e-" + "9" * 40, "0"), ("0e999999999999999999", "0"), ("0e" + "9" * 40, "0"),
    ("9007199254740991." + "0" * 60, "9007199254740991"),
    ("9007199254740990." + "9" * 60, "9007199254740991"),
    ("-9007199254740990." + "9" * 60, "-9007199254740991"),
    ("9007199254740991" + "0" * 40 + "e-40", "9007199254740991"),
    ("0.9007199254740991e16", "9007199254740991"),
    ("0." + "0" * 60 + "1", "1e-61"),
], ids=lambda t: t[:40])
def test_numbers_inside_ijson_accepted(text, expected):
    assert canon(text) == expected


@pytest.mark.parametrize("literal,inside", [
    ("0", True), ("-0", True), ("0.0e-5", True), ("0e" + "9" * 30, True),
    ("9007199254740991", True), ("9007199254740992", False),
    ("9007199254740991.0000", True), ("9007199254740991.00000000000000001", False),
    ("9007199254740990.99999999999999999999999999999", True),
    ("900719925474099.1e1", True), ("900719925474099.11e1", False),
    ("0.000009007199254740991e21", True), ("0.000009007199254740992e21", False),
    ("1e15", True), ("1e16", False), ("9.99e15", False), ("8.99e15", True),
    ("1e1000000", False), ("1e-1000000", True),
    ("1e999999999999999999", False), ("1e-999999999999999999", True),
    ("1e" + "0" * 40 + "5", True), ("1e+" + "0" * 40 + "17", False),
    ("1" * 15, True), ("1" * 17, False), ("0." + "9" * 1000, True),
])
def test_literal_in_range_table(literal, inside):
    assert jcs.literal_in_range(literal) is inside
    assert jcs.literal_in_range("-" + literal.lstrip("-")) is inside     # by magnitude


def test_range_is_decided_without_building_the_value():
    # An exponent with thousands of digits would not even fit int()'s default limit.
    assert jcs.literal_in_range("1e" + "9" * 5000) is False
    assert jcs.literal_in_range("1e-" + "9" * 5000) is True
    assert canon("1e-" + "9" * 5000) == "0"


def test_in_range_for_built_values():
    assert jcs.in_range(9007199254740991) and not jcs.in_range(9007199254740992)
    assert jcs.in_range(0.5) and not jcs.in_range(1e16)
    assert not jcs.in_range(float("inf")) and not jcs.in_range(float("nan"))
    assert not jcs.in_range("1") and not jcs.in_range(True)


@pytest.mark.parametrize("text", ['"\\ud800"', '"\\udc00x"', '{"\\ud800": 1}', '["a\\ud83d"]',
                                  '"\ud800"', '{"\udc00": 1}'])
def test_lone_surrogates_rejected(text):
    with pytest.raises(jcs.ParseError) as err:
        jcs.parse_strict(text)
    assert err.value.kind == jcs.INVALID_SURROGATE


def test_raw_lone_surrogate_rejected_by_canonicalize():
    with pytest.raises(jcs.CanonicalizationError):
        jcs.canonicalize("\ud800")
    with pytest.raises(jcs.CanonicalizationError):
        jcs.canonicalize({"\ud800": 1})


def test_paired_surrogate_escape_is_the_character():
    assert canon('"\\ud83d\\ude00"') == '"\U0001F600"'


def test_duplicate_keys_rejected():
    for text in ('{"a": 1, "b": {"c": 1, "c": 2}}', '{"a": 1, "\\u0061": 1}'):
        with pytest.raises(jcs.ParseError) as err:
            jcs.parse_strict(text)
        assert err.value.kind == jcs.DUPLICATE_KEY


@pytest.mark.parametrize("text", ["01", "1.", ".5", "1e", "+1", "Infinity", "-NaN", "NaN",
                                  "[Infinity]", "-Infinity", "{", "1 2", "", "-01", "1.e5"])
def test_not_json_rejected(text):
    with pytest.raises(jcs.ParseError) as err:
        jcs.parse_strict(text)
    assert err.value.kind == jcs.NOT_JSON


def test_minimal_escaping_and_no_normalization():
    # Only ", \ and U+0000-U+001F are escaped; DEL, U+2028 and "/" are literal.
    s = "\"\\\b\t\n\f\r\x00\x1f\x7f /\u00e9\u2028e\u0301"
    out = jcs.canonicalize(s)
    assert out == '"\\"\\\\\\b\\t\\n\\f\\r\\u0000\\u001f\x7f /\u00e9\u2028e\u0301"'


def test_nested_sorting_arrays_keep_order_no_whitespace():
    assert canon('{ "b": [3, {"z": 1, "a": 2}], "a": { "d": null, "c": true } }') == \
        '{"a":{"c":true,"d":null},"b":[3,{"a":2,"z":1}]}'


def test_values_without_a_json_form_refused():
    for value in ({1: "a"}, (1, 2), {1, 2}, b"x", float("nan")):
        with pytest.raises(jcs.CanonicalizationError):
            jcs.canonicalize(value)


def test_nesting_limit_is_generous_and_needs_no_stack():
    ok = "[" * jcs.MAX_DEPTH + "]" * jcs.MAX_DEPTH
    assert jcs.MAX_DEPTH >= 1000
    assert canon(ok) == ok
    deep = "[" * (jcs.MAX_DEPTH + 1) + "]" * (jcs.MAX_DEPTH + 1)
    with pytest.raises(jcs.ParseError) as err:
        jcs.parse_strict(deep)
    assert err.value.kind == jcs.TOO_DEEP
    assert jcs.parse_strict('["' + "[" * 2000 + '"]') == ["[" * 2000]   # brackets in strings


def test_errors_never_quote_input():
    marker = "do-not-echo-this"
    for text in (f'{{"{marker}": 1, "{marker}": 2}}', f'"{marker}', f'"{marker}\\ud800"',
                 f'{{"{marker}": 1e999}}', f'[{marker}]'):
        with pytest.raises(jcs.ParseError) as err:
            jcs.parse_strict(text)
        assert marker not in str(err.value) and marker not in repr(err.value)
        # no chained exception carries the text either
        assert err.value.__cause__ is None
        assert err.value.__context__ is None or err.value.__suppress_context__


# ------------------------------------------------------- the shared vectors

def _vectors() -> list:
    out = []
    for n, line in enumerate(VECTORS.read_text(encoding="ascii").splitlines(), 1):
        if line.strip():
            vector = json.loads(line)
            out.append(pytest.param(vector, id=f"{n}:{vector.get('name')}"[:60]))
    return out


@pytest.mark.parametrize("vector", _vectors())
def test_shared_vector(vector):
    """Each vector through this module: the canonical text, or the refusal it names."""
    if "reject" in vector:
        with pytest.raises((jcs.ParseError, jcs.CanonicalizationError)) as err:
            jcs.canonicalize(jcs.parse_strict(vector["input"]))
        assert getattr(err.value, "kind", None) == vector["reject"]
    else:
        assert canon(vector["input"]) == vector["canonical"]


def test_shared_vectors_shape():
    """The file's shape, as the other implementation's test reads it."""
    raw = VECTORS.read_bytes()
    raw.decode("ascii")                       # non-ASCII only as \\u escapes
    assert raw.endswith(b"\n") and b"\r" not in raw
    names = []
    for line in raw.decode("ascii").splitlines():
        assert line.strip(), "no blank lines"
        vector = json.loads(line)
        assert isinstance(vector.get("name"), str) and isinstance(vector.get("input"), str)
        assert ("canonical" in vector) != ("reject" in vector), "a vector has canonical or reject"
        assert set(vector) in ({"name", "input", "canonical"}, {"name", "input", "reject"})
        if "canonical" in vector:
            assert isinstance(vector["canonical"], str)
        else:
            assert vector["reject"] in REASONS
        names.append(vector["name"])
    assert len(names) == len(set(names)), "names are unique"


def test_shared_vectors_cover_the_agreed_cases():
    names = {json.loads(line)["name"] for line in VECTORS.read_text(encoding="ascii").splitlines()}
    by_input = {json.loads(line)["input"]: json.loads(line)
                for line in VECTORS.read_text(encoding="ascii").splitlines()}
    assert {f"appendix-b-{bits}" for bits, _ in APPENDIX_B} <= names
    assert {"rfc8785-3.2.2-sample-as-published", "rfc8785-3.2.2-sample-without-1e30",
            "rfc8785-3.2.3-sorting"} <= names
    for text in OUT_OF_RANGE_TEXTS[:30]:
        assert by_input[text]["reject"] == jcs.OUT_OF_RANGE
    assert by_input["9007199254740991.00000000000000001"]["reject"] == jcs.OUT_OF_RANGE
    for text in ("01", "1.", ".5", "1e", "+1", "Infinity", "-NaN", "NaN"):
        assert by_input[text]["reject"] == jcs.NOT_JSON
    assert by_input["-0"]["canonical"] == "0"
