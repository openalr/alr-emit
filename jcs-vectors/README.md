# Canonical JSON test vectors

`jcs-vectors.jsonl` holds test cases for canonical JSON as alr-emit computes it
(`alr_emit/jcs.py`): RFC 8785, the JSON Canonicalization Scheme, read under
strict rules. alr-emit uses the canonical form to tell whether two copies of a
record are the same record.

The file is shared with another implementation of the same rules, which runs
every case too. A change to the file, or to the rules, must be made in both
implementations at once.

Like the rest of this repository, the file is licensed under the Apache
License, Version 2.0 (see `LICENSE`).

## Format

One case per line, each a JSON object with a unique `name`:

    {"name": "...", "input": "...", "canonical": "..."}
    {"name": "...", "input": "...", "reject": "<reason>"}

- `input` is the JSON text to read.
- `canonical` is the canonical text it must produce.
- `reject` says that the text must be refused, and names why, in one word:
  `not_json` (not RFC 8259 JSON), `duplicate_key` (an object repeats a key),
  `invalid_surrogate` (text holds a lone surrogate, escaped or raw), or
  `out_of_range` (a number whose exact decimal value is larger than 2^53-1 in
  magnitude).

The file is ASCII. A character outside ASCII appears only inside a JSON
string, written as a `\u` escape; a reader decodes it as JSON does.

## The rules the cases pin

- Strict JSON only: no `NaN`, `Infinity`, leading zeros, `1.`, `.5`, `+1` or
  `1e`; an object that repeats a key and a lone surrogate are refused.
- A number is in range when its exact decimal value is at most 2^53-1 in
  magnitude, decided from the digits and the exponent as written (never from
  a rounded value): `9007199254740991.00000000000000001` is refused,
  `1e-1000000` is in range and reads as 0, and `-0` in any spelling is in range.
- Numbers are written as ECMAScript writes the IEEE double nearest the value,
  strings with only the escapes RFC 8785 requires and no Unicode
  normalization, object members sorted by their keys' UTF-16 code units,
  arrays in order, with no whitespace. There is no tolerance for money
  amounts: `1.9589796999999995` and `1.9589797` stay different.

## What the cases cover

- Every number of RFC 8785 Appendix B, written as the JSON number text of its
  ECMAScript form (`-0` for the negative zero). A number outside the range is
  a refusal (`out_of_range`). The Appendix's NaN and Infinity bit patterns are
  not here: JSON text cannot express them, so they cannot be an `input`.
- The samples of RFC 8785 sections 3.2.2 and 3.2.3. The 3.2.2 sample as
  published holds `1E30`, which is out of range: it is a refusal, and the
  sample without that number is a case of its own.
- The range table: each literal as a plain value, as an object member's value
  and nested two levels deep; numbers just inside and just outside the range,
  with long mantissas and exponents of any size.
- Lone surrogates, repeated keys, spellings that are not JSON, the forms of
  `-0`, escaping, and text that must not be normalized.

A limit on nesting depth is each implementation's own and is not part of the
shared rules; no case depends on one.
