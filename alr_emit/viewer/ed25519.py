"""Ed25519 signature VERIFICATION, pure Python, standard library only.

This is RFC 8032 section 5.1.7: pure Ed25519, no context string, no
prehash. It checks a price book's detached signature; nothing in this
package signs anything, so there is no signing code here.

``verify(public_key, message, signature)`` returns None when the
signature is good and raises ``SignatureRefused`` for anything else:

- a signature that is not 64 bytes, or a key that is not 32 bytes;
- a non-canonical ``S`` (``S >= L``);
- a key or ``R`` whose encoding is not canonical (``y >= p``) or does not
  decode to a point on the curve;
- a signature that does not satisfy ``[8][S]B = [8]R + [8][k]A``.

It raises nothing else, whatever it is given. It is not constant-time;
it only checks public data, so that does not matter here.
"""

from __future__ import annotations

import hashlib

P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
_SQRT_M1 = pow(2, (P - 1) // 4, P)


class SignatureRefused(ValueError):
    """The signature, key or message does not verify."""


def _recover_x(y: int, sign: int) -> int | None:
    """RFC 8032 section 5.1.3, steps 2 to 4; None when there is no such point."""
    if y >= P:
        return None
    u = (y * y - 1) % P
    v = (D * y * y + 1) % P
    x = u * pow(v, 3, P) * pow(u * pow(v, 7, P), (P - 5) // 8, P) % P
    vxx = v * x * x % P
    if vxx == u:
        pass
    elif vxx == (-u) % P:
        x = x * _SQRT_M1 % P
    else:
        return None
    if x == 0 and sign:
        return None
    if x & 1 != sign:
        x = P - x
    return x


def _decode_point(raw: bytes) -> tuple[int, int, int, int] | None:
    """A 32-byte encoding as an extended point (X, Y, Z, T); None if it is not one."""
    value = int.from_bytes(raw, "little")
    sign = value >> 255
    y = value & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % P)


def _add(p1, p2):
    a = (p1[1] - p1[0]) * (p2[1] - p2[0]) % P
    b = (p1[1] + p1[0]) * (p2[1] + p2[0]) % P
    c = 2 * p1[3] * p2[3] * D % P
    d = 2 * p1[2] * p2[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(scalar: int, point):
    result = (0, 1, 1, 0)
    while scalar > 0:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _equal(p1, p2) -> bool:
    return ((p1[0] * p2[2] - p2[0] * p1[2]) % P == 0
            and (p1[1] * p2[2] - p2[1] * p1[2]) % P == 0)


_BY = 4 * pow(5, P - 2, P) % P
_BASE = (_recover_x(_BY, 0), _BY, 1, _recover_x(_BY, 0) * _BY % P)


def verify(public_key: bytes, message: bytes, signature: bytes) -> None:
    """Check ``signature`` over ``message`` with ``public_key``; raises ``SignatureRefused``."""
    if not all(isinstance(v, (bytes, bytearray)) for v in (public_key, message, signature)):
        raise SignatureRefused("the key, message and signature must be bytes")
    public_key, message, signature = bytes(public_key), bytes(message), bytes(signature)
    if len(signature) != 64:
        raise SignatureRefused(f"a signature is 64 bytes, not {len(signature)}")
    if len(public_key) != 32:
        raise SignatureRefused(f"a public key is 32 bytes, not {len(public_key)}")
    a = _decode_point(public_key)
    if a is None:
        raise SignatureRefused("the public key is not a point on the curve")
    r_raw, s_raw = signature[:32], signature[32:]
    r = _decode_point(r_raw)
    if r is None:
        raise SignatureRefused("the signature's R is not a point on the curve")
    s = int.from_bytes(s_raw, "little")
    if s >= L:
        raise SignatureRefused("the signature's S is not canonical (S >= L)")
    k = int.from_bytes(hashlib.sha512(r_raw + public_key + message).digest(), "little") % L
    left = _mul(8, _mul(s, _BASE))
    right = _mul(8, _add(r, _mul(k, a)))
    if not _equal(left, right):
        raise SignatureRefused("the signature does not verify")
