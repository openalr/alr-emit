"""The built-in Ed25519 verifier against the RFC 8032 section 7.1 vectors.

The vectors are read from ``tests/pricebook_vectors/rfc8032-7.1.txt``, a
copy of the published vector file. Nothing here signs anything: the
vectors carry the signatures.
"""

from __future__ import annotations

import ast
import hashlib
import random
import time
from pathlib import Path

import pytest

from alr_emit.viewer import ed25519
from alr_emit.viewer.ed25519 import L, P, SignatureRefused, verify

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors" / "rfc8032-7.1.txt"
NAMES = ("TEST 1", "TEST 2", "TEST 3", "TEST 1024", "TEST SHA(abc)")


def _vectors() -> dict[str, dict[str, bytes]]:
    found: dict[str, dict[str, bytes]] = {}
    current: dict[str, bytes] | None = None
    for line in VECTORS.read_text(encoding="ascii").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if key == "name":
            current = found.setdefault(value, {})
        elif key == "message_length":
            current["length"] = int(value)
        else:
            current[key] = bytes.fromhex(value)
    return found


VECTOR_SET = _vectors()


def _flip(data: bytes, bit: int) -> bytes:
    out = bytearray(data)
    out[bit // 8] ^= 1 << (bit % 8)
    return bytes(out)


def test_the_vector_file_holds_the_five_rfc_vectors():
    assert sorted(VECTOR_SET) == sorted(NAMES)
    for name in NAMES:
        v = VECTOR_SET[name]
        assert len(v["public_key"]) == 32 and len(v["signature"]) == 64
        assert len(v["message"]) == v["length"]


@pytest.mark.parametrize("name", NAMES)
def test_each_rfc_vector_verifies(name):
    v = VECTOR_SET[name]
    assert verify(v["public_key"], v["message"], v["signature"]) is None


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("bit", [0, 7, 100, 255])
def test_one_flipped_bit_in_the_key_or_signature_refuses(name, bit):
    v = VECTOR_SET[name]
    with pytest.raises(SignatureRefused):
        verify(_flip(v["public_key"], bit), v["message"], v["signature"])
    with pytest.raises(SignatureRefused):
        verify(v["public_key"], v["message"], _flip(v["signature"], bit))
    with pytest.raises(SignatureRefused):
        verify(v["public_key"], v["message"], _flip(v["signature"], 256 + bit))


@pytest.mark.parametrize("name", [n for n in NAMES if n != "TEST 1"])   # TEST 1's message is empty
def test_one_flipped_bit_in_the_message_refuses(name):
    v = VECTOR_SET[name]
    for bit in (0, len(v["message"]) * 8 - 1):
        with pytest.raises(SignatureRefused, match="does not verify"):
            verify(v["public_key"], _flip(v["message"], bit), v["signature"])


def test_one_more_byte_of_message_refuses():
    v = VECTOR_SET["TEST 1"]
    with pytest.raises(SignatureRefused, match="does not verify"):
        verify(v["public_key"], b"\x00", v["signature"])


@pytest.mark.parametrize("name", NAMES)
def test_a_non_canonical_s_refuses(name):
    v = VECTOR_SET[name]
    s = int.from_bytes(v["signature"][32:], "little")
    bumped = v["signature"][:32] + (s + L).to_bytes(32, "little")
    with pytest.raises(SignatureRefused, match="S >= L"):
        verify(v["public_key"], v["message"], bumped)


def test_a_key_that_is_not_a_curve_point_refuses():
    v = VECTOR_SET["TEST 1"]
    not_a_point = (2).to_bytes(32, "little")       # y = 2 has no x on the curve
    with pytest.raises(SignatureRefused, match="not a point"):
        verify(not_a_point, v["message"], v["signature"])


@pytest.mark.parametrize("y", [P, P + 1, 2 ** 255 - 1])
def test_a_non_canonical_point_encoding_refuses(y):
    v = VECTOR_SET["TEST 1"]
    with pytest.raises(SignatureRefused, match="not a point"):
        verify(y.to_bytes(32, "little"), v["message"], v["signature"])
    with pytest.raises(SignatureRefused, match="R is not a point"):
        verify(v["public_key"], v["message"], y.to_bytes(32, "little") + v["signature"][32:])


def test_x_zero_with_the_sign_bit_set_refuses():
    v = VECTOR_SET["TEST 1"]
    with pytest.raises(SignatureRefused, match="not a point"):
        verify((1 | (1 << 255)).to_bytes(32, "little"), v["message"], v["signature"])


@pytest.mark.parametrize("length", [0, 63, 65, 128])
def test_a_signature_that_is_not_64_bytes_refuses(length):
    v = VECTOR_SET["TEST 2"]
    sig = (v["signature"] * 3)[:length]
    with pytest.raises(SignatureRefused, match="64 bytes"):
        verify(v["public_key"], v["message"], sig)


@pytest.mark.parametrize("length", [0, 31, 33])
def test_a_key_that_is_not_32_bytes_refuses(length):
    v = VECTOR_SET["TEST 2"]
    with pytest.raises(SignatureRefused, match="32 bytes"):
        verify((v["public_key"] * 2)[:length], v["message"], v["signature"])


@pytest.mark.parametrize("bad", [None, "text", 7, ["x"]])
def test_input_that_is_not_bytes_refuses(bad):
    v = VECTOR_SET["TEST 2"]
    for args in ((bad, v["message"], v["signature"]), (v["public_key"], bad, v["signature"]),
                 (v["public_key"], v["message"], bad)):
        with pytest.raises(SignatureRefused):
            verify(*args)


def test_random_input_raises_only_the_refusal():
    rng = random.Random(8032)
    v = VECTOR_SET["TEST 3"]
    for _ in range(40):
        key = bytes(rng.getrandbits(8) for _ in range(rng.choice((31, 32, 32, 33))))
        sig = bytes(rng.getrandbits(8) for _ in range(rng.choice((63, 64, 64, 65))))
        with pytest.raises(SignatureRefused):
            verify(key, v["message"], sig)


def test_the_module_verifies_only_and_uses_the_standard_library_only():
    source = Path(ed25519.__file__).read_text(encoding="utf-8")
    imports = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imports.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.add((node.module or "").split(".")[0])
    assert imports == {"__future__", "hashlib"}
    public = {n for n in dir(ed25519) if not n.startswith("_")}
    assert not [n for n in public if "sign" in n.lower() and n != "SignatureRefused"]


def test_one_verify_is_well_under_a_second():
    v = VECTOR_SET["TEST 1024"]
    start = time.perf_counter()
    verify(v["public_key"], v["message"], v["signature"])
    assert time.perf_counter() - start < 1.0


def test_the_check_is_the_cofactored_equation():
    """``[8][S]B = [8]R + [8][k]A``, not the cofactorless ``[S]B = R + [k]A``.

    With A the point of order 4 (encoded as 32 zero bytes), R the identity
    and S = 0, the two equations disagree whenever k is not a multiple of 4:
    the cofactored one holds ([8][k]A is the identity), the cofactorless one
    does not ([k]A is not). So a verifier that drops the factor 8 refuses
    this signature. (Only the built-in key is ever used, and it is not of
    small order.)
    """
    key = bytes(32)                                      # y = 0: the point of order 4
    r_raw = (1).to_bytes(32, "little")                   # y = 1: the identity
    message = b"cofactored"
    k = int.from_bytes(hashlib.sha512(r_raw + key + message).digest(), "little") % L
    assert k % 4 != 0
    a, r, base = ed25519._decode_point(key), ed25519._decode_point(r_raw), ed25519._BASE
    assert ed25519._equal(ed25519._mul(4, a), (0, 1, 1, 0))                  # order 4
    assert not ed25519._equal(ed25519._mul(0, base), ed25519._add(r, ed25519._mul(k, a)))
    verify(key, message, r_raw + bytes(32))              # accepted: the cofactored check holds
