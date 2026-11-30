"""``alr check``'s probe of a running ``alr otel-sink``.

It reads the endpoint the ``alr otel-env`` settings file names
(``<state>/otel/otel.env``) and, only when its host is a loopback host,
sends ONE request: an OTLP logs request with no records, which the sink
answers 200 and stores nothing for (``otel.parse_otlp_logs`` finds no row),
so no session's events are written and no "receiving events" line is printed.
It exports no record and no telemetry; the token goes only to that loopback
address and no line shows it. Kept apart from ``otel`` so the sink module
stays receive-only.
"""

from __future__ import annotations

import http.client
import ipaddress
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from .display import clean
from .otel import (SettingsRefused, bind_address, endpoint, env_path, refuse_linked_dir,
                   settings_dir_chain)

ENDPOINT_KEY = "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"
PROBE_TIMEOUT_S = 1.0
MAX_ENV_FILE = 64 * 1024
# The hosts the probe contacts: localhost and the IPv4 and IPv6 loopback
# addresses (built from their numbers, as otel.LOOPBACK_V4 is).
LOOPBACK_HOSTS = ("localhost", str(ipaddress.IPv4Address(0x7F000001)),
                  str(ipaddress.IPv6Address(1)))
PROBE_BODY = b'{"resourceLogs":[]}'
LOGS_PATH = "/v1/logs"
AGAIN = "run alr otel-env to write it again"


# The keys alr otel-env writes (``otel.telemetry_settings``), each on its own
# ``export KEY=VALUE`` line.
SETTINGS_KEYS = ("CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_LOGS_EXPORTER",
                 "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL", ENDPOINT_KEY)
EXPORT_PREFIX = "export "
# Characters a settings value never holds: a shell reads each of them as
# syntax (quoting, expansion, a second command, a redirect, a glob or a tilde).
VALUE_FORBIDDEN = frozenset("$`;&|<>\\()'\"{}*?~")
SHAPE_REFUSED = "otel.env is not in the shape alr otel-env writes; run it again"


class NotSettingsShape(SettingsRefused):
    """The settings file is not in the exact shape ``alr otel-env`` writes."""


def _shape_value(value: str) -> bool:
    """True for a value alr otel-env could have written: non-empty printable
    ASCII with no space and none of ``VALUE_FORBIDDEN``."""
    return bool(value) and all(0x21 <= ord(ch) <= 0x7E and ch not in VALUE_FORBIDDEN
                               for ch in value)


def settings_endpoint(path: Path) -> str | None:
    """The ``OTEL_EXPORTER_OTLP_LOGS_ENDPOINT`` a settings file names, or None
    when it names none. A file larger than ``MAX_ENV_FILE`` or not UTF-8 raises
    ``SettingsRefused``.

    The file is read as the shell that sources it reads it, by accepting only
    the shape ``alr otel-env`` writes: lines end at a newline only; each is a
    comment (``#`` first), empty, or exactly ``export KEY=VALUE`` with KEY one
    of ``SETTINGS_KEYS`` (each at most once) and VALUE as ``_shape_value``
    allows. Any other line (``declare``, ``readonly``, ``unset``, two
    assignments, a leading space, text after the value) raises
    ``NotSettingsShape``, so a file a shell would read another way is never
    probed."""
    with open(path, "rb") as fh:
        data = fh.read(MAX_ENV_FILE + 1)
    if len(data) > MAX_ENV_FILE:
        raise SettingsRefused("too large")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SettingsRefused("not UTF-8") from None
    seen: dict[str, str] = {}
    for line in text.split("\n"):
        if line == "" or line.startswith("#"):
            continue
        if not line.startswith(EXPORT_PREFIX):
            raise NotSettingsShape(SHAPE_REFUSED)
        key, sep, value = line[len(EXPORT_PREFIX):].partition("=")
        if not sep or key not in SETTINGS_KEYS or key in seen or not _shape_value(value):
            raise NotSettingsShape(SHAPE_REFUSED)
        seen[key] = value
    return seen.get(ENDPOINT_KEY)


SCHEME_PREFIX = "http://"
# The authority ends at the first of these; with no backslash in the address,
# every URL parser agrees on where it ends.
AUTHORITY_END = "/?#"
# The bracketed IPv6 loopback host, as the authority spells it.
V6_LOOPBACK = "[" + LOOPBACK_HOSTS[2] + "]"


def strict_loopback(url: str) -> tuple[str, int | None] | None:
    """The endpoint's host (as ``urlsplit`` names it) and port (None when none
    is given), or None unless the address is plainly a loopback http address
    to every parser: the scheme is exactly ``http``; the address is printable
    ASCII with no backslash and no space; the authority has no ``@`` (no user
    part) and no ``%``; its host is exactly ``localhost``, the IPv4 loopback
    address or the bracketed ``::1``; its port is decimal digits only. This
    parse is the decision; ``urlsplit`` must agree with it or the address is
    refused, so a harness that parses it another way cannot be sent elsewhere."""
    if not url.startswith(SCHEME_PREFIX):
        return None
    if any(not (0x21 <= ord(ch) <= 0x7E) or ch == "\\" for ch in url):
        return None
    rest = url[len(SCHEME_PREFIX):]
    end = min((i for i in (rest.find(c) for c in AUTHORITY_END) if i >= 0), default=len(rest))
    authority = rest[:end]
    if "@" in authority or "%" in authority:
        return None
    if authority.startswith("["):
        host, sep, after = authority.partition("]")
        host += sep
        if after and not after.startswith(":"):
            return None
        port_text = after[1:] if after else None
    else:
        host, sep, port_text = authority.partition(":")
        if not sep:
            port_text = None
    if host not in (LOOPBACK_HOSTS[0], LOOPBACK_HOSTS[1], V6_LOOPBACK):
        return None
    if port_text is not None and not (port_text and port_text.isascii()
                                      and port_text.isdigit()):
        return None
    name = LOOPBACK_HOSTS[2] if host == V6_LOOPBACK else host
    port = int(port_text) if port_text is not None else None
    try:
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.username is not None or parts.password is not None:
            return None
        if parts.hostname != name or parts.port != port:
            return None
    except ValueError:
        return None
    return name, port


def probe(url: str, timeout: float = PROBE_TIMEOUT_S) -> list[str]:
    """One line each: the sink is reachable, the token is accepted, ``/v1/logs``
    answers. Only a loopback host is contacted, decided by ``strict_loopback``;
    any other address is refused with a line and never contacted. The address
    is shown with ``<token>`` in the token's place. A sink that is not running
    is one informational line."""
    found = strict_loopback(url)
    if found is None:
        return ["otel-sink: refused: the endpoint is not a plain http address on the loopback "
                "interface (localhost, the IPv4 loopback address or ::1, with a decimal port); "
                f"not contacted, so the token was not sent ({AGAIN})"]
    host, port = found[0], 80 if found[1] is None else found[1]
    parts = urlsplit(url)
    segments = parts.path.lstrip("/").split("/")
    token, rest = segments[0], "/" + "/".join(segments[1:])
    shown = clean(endpoint(host, port, "<token>"))
    lines = []
    conn = http.client.HTTPConnection(bind_address(host), port, timeout=timeout)
    try:
        try:
            conn.connect()
        except OSError:
            return [f"otel-sink: no sink is running at {shown} (start it with: alr otel-sink)"]
        lines.append(f"otel-sink: reachable at {shown}")
        try:
            conn.request("POST", f"/{token}{rest}", body=PROBE_BODY,
                         headers={"Content-Type": "application/json"})
            status = conn.getresponse().status
        except (OSError, ValueError, http.client.HTTPException):
            lines.append("otel-sink: the sink did not answer (in time, or to this address); "
                         "token and /v1/logs not checked")
            return lines
    finally:
        conn.close()
    if status == 401:
        return lines + [f"otel-sink: token refused: the settings file's token is not this "
                        f"install's ({AGAIN})",
                        "otel-sink: /v1/logs not checked (the token was refused)"]
    lines.append("otel-sink: token accepted")
    if rest.rstrip("/") != LOGS_PATH:
        lines.append(f"otel-sink: the endpoint's path does not end in /v1/logs, so Claude Code's "
                     f"events would be dropped ({AGAIN})")
    elif status == 200:
        lines.append("otel-sink: /v1/logs answers")
    else:
        lines.append(f"otel-sink: /v1/logs answered {status}, not 200: is this alr otel-sink?")
    return lines


def check_lines(env: Mapping[str, str] | None = None) -> list[str]:
    """``alr check``'s sink lines: none when the settings file does not exist;
    else the ``probe`` of the endpoint it names."""
    path = env_path(env)
    for directory in settings_dir_chain(env):      # its named parent, the state root, <state>/otel
        try:
            refuse_linked_dir(directory)
        except SettingsRefused:
            return [f"otel-sink: refused: {directory} is a symbolic link (or cannot be "
                    "checked), not a directory; the settings file was not read through it "
                    "and nothing was contacted"]
    try:
        url = settings_endpoint(path)
    except FileNotFoundError:
        return []
    except NotSettingsShape:
        return [f"otel-sink: refused: {SHAPE_REFUSED}"]     # and nothing is contacted
    except SettingsRefused:
        return [f"otel-sink: {path} is not a settings file alr can read (too large, or not "
                f"UTF-8 text); {AGAIN}"]
    except OSError as exc:
        return [f"otel-sink: cannot read {path} ({type(exc).__name__})"]
    if not url:
        return [f"otel-sink: {path} names no {ENDPOINT_KEY} ({AGAIN})"]
    return probe(url)
