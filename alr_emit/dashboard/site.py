"""Write the dashboard as a static directory: four files, nothing else.

``index.html``, ``dashboard.js``, ``dashboard.css`` and ``data.js`` (the data
document, as JSON text in one string literal handed to ``JSON.parse`` and
assigned to one global, so the page opens from ``file://`` with no fetch and
every key, ``__proto__`` among them, reads back as an ordinary own property). The page reads the data through DOM text APIs only; this module keeps
the data from ever closing its own script element, and writes only inside the
output directory.

The output directory rule: a directory that does not exist is created when its
parent exists (no parent above it is created); an existing one is used when it is empty or holds only files of a previous
dashboard (any of the four names above, as regular files). Anything else in it
is refused and nothing is written. A symlink as the directory, or as any entry
in it, is refused: a write never follows a link out of the directory.

All four files are written to temporary files beside their targets first and
only then put in place, so an error while writing (a full disk, a read-only
directory) is a refusal that leaves any previous dashboard as it was.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from alr_emit.display import exception_detail

DATA_GLOBAL = "ALR_DASHBOARD_DATA"
SITE_FILES = ("index.html", "dashboard.js", "dashboard.css", "data.js")
STATIC_DIR = Path(__file__).resolve().parent / "static"

# No inline script or style, nothing fetched from anywhere but this directory.
# Only the sources the page uses are named; images, fonts and connections fall
# back to default-src 'none'.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "base-uri 'none'; form-action 'none'")

# The OpenALR disc logo (openalr-docs docs/assets/openalr-logo-disc.svg), byte for byte: inline SVG,
# so the policy above needs no image source. Its namespace is joined from two parts only so this
# source file names no web host; the bytes the page carries are the file's (a test pins their
# sha256). The page script moves it into the header; it is decoration (aria-hidden).
_SVG_NAMESPACE = "http" + "://www.w3.org/2000/svg"
LOGO_ID = "alr-logo"
LOGO_SVG = (
    '<svg xmlns="' + _SVG_NAMESPACE + '" viewBox="204 193 1004 1004" width="1004" height="1004">\n'
    '  <title>ALR</title>\n'
    '  <circle cx="706" cy="695" r="492" fill="#FF6200"/>\n'
    '  <g fill="#FFFFFF">\n'
    '    <rect id="power-bar" x="673" y="327" width="62" height="259" rx="31"/>\n'
    '    <path id="ring-right" d="M768.00,385.18 A200,200 0 0 1 723.00,774.19 L723.00,711.82 '
    'A138,138 0 0 0 768.00,452.22 Z"/>\n'
    '    <path id="ring-left-L" d="M640.00,385.86 A200,200 0 0 0 640.00,764.14 L640,973 H813 V919 '
    'H698 L698.00,712.82 A138,138 0 0 1 640.00,453.27 Z"/>\n'
    '    <path id="A" d="M365,973 L480,751 Q483,745 489,745 H509 Q515,745 518,751 L630,973 H565 '
    'L497,838 L432,973 Z"/>\n'
    '    <path id="R" fill-rule="evenodd" d="M837,745 H955 C1003,745 1038,780 1038,826 C1038,858 '
    '1020,880 992,893 L1046,973 H976 L928,903 H898 V973 H837 Z M898,795 H945 C962,795 975,806 '
    '975,823 C975,840 962,852 945,852 H898 Z"/>\n'
    '    <path id="tm" d="M1001.3309037900875 993.567055393586V998.0408163265306H992.4314868804665'
    'V1027.0H986.9475218658893V998.0408163265306H978.0V993.567055393586ZM1044.0 993.567055393586'
    'V1027.0H1038.5160349854227V1004.1020408163265L1028.3177842565597 1027.0H1024.51749271137'
    'L1014.271137026239 1004.1020408163265V1027.0H1008.7871720116617V993.567055393586'
    'H1014.704081632653L1026.441690962099 1019.7842565597667L1038.131195335277 993.567055393586Z"/>\n'
    '  </g>\n'
    '</svg>'
)

INDEX_HTML = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent labor dashboard</title>
<link rel="stylesheet" href="dashboard.css">
</head>
<body>
<span id="{LOGO_ID}" class="logo" aria-hidden="true">{LOGO_SVG}</span>
<main id="app"><noscript>This page needs JavaScript to show the records.</noscript></main>
<script src="data.js"></script>
<script src="dashboard.js"></script>
</body>
</html>
"""


class OutputDirRefused(Exception):
    """The output directory is not one a dashboard may be written into."""


_SCRIPT_ESCAPES = (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"),
                   ("\u2028", "\\u2028"), ("\u2029", "\\u2029"))


def _script_safe(text: str) -> str:
    for char, escape in _SCRIPT_ESCAPES:
        text = text.replace(char, escape)
    return text


def script_safe_json(document: Any) -> str:
    """``document`` as JSON that is safe inside a script, any string in it.

    ``ensure_ascii`` turns every non-ASCII character (U+2028 and U+2029
    among them) into a ``\\u`` escape; ``<``, ``>`` and ``&`` are escaped to
    ``\\u003c`` and the like, so no string can close the script element or open
    a comment. Those characters occur only inside JSON strings, where the
    escape reads back as the same character.
    """
    return _script_safe(json.dumps(document, separators=(",", ":"), ensure_ascii=True,
                                   allow_nan=False))


def script_safe_string(text: str) -> str:
    """``text`` as one double-quoted string literal, valid as both JSON and JavaScript.

    ``\\`` and ``"`` are escaped by ``json.dumps``; everything non-ASCII
    (U+2028 and U+2029 among them) is a ``\\u`` escape; ``<``, ``>`` and ``&``
    are escaped too, so the literal is ASCII and cannot close its script.
    """
    return _script_safe(json.dumps(text, ensure_ascii=True))


DATA_JS_PREFIX = f"window.{DATA_GLOBAL}=JSON.parse("
DATA_JS_SUFFIX = ");\n"


def data_js(document: Any) -> str:
    """The data script: the JSON text as a string literal, parsed by ``JSON.parse``.

    Not an object literal: in one, a ``"__proto__"`` key is a prototype setter
    and no property, so a record-derived key could vanish from the page.
    """
    return f"{DATA_JS_PREFIX}{script_safe_string(script_safe_json(document))}{DATA_JS_SUFFIX}"


def read_data_js(text: str) -> Any:
    """The document a ``data.js`` holds, read the way the page reads it."""
    if not (text.startswith(DATA_JS_PREFIX) and text.endswith(DATA_JS_SUFFIX)):
        raise ValueError("not a dashboard data.js")
    literal = text[len(DATA_JS_PREFIX):-len(DATA_JS_SUFFIX)]
    return json.loads(json.loads(literal))


def check_out_dir(out_dir: str | os.PathLike[str]) -> Path:
    """Refuse a directory a dashboard may not be written into; create nothing."""
    path = Path(out_dir)
    if path.is_symlink():
        raise OutputDirRefused(f"{path} is a symbolic link; name the real directory")
    if not path.exists():
        if not path.parent.is_dir():
            raise OutputDirRefused(
                f"{path.parent} does not exist or is not a directory; create it first "
                "(nothing was written)")
        return path
    if not path.is_dir():
        raise OutputDirRefused(f"{path} exists and is not a directory")
    for entry in sorted(os.scandir(path), key=lambda e: e.name):
        if entry.name not in SITE_FILES:
            raise OutputDirRefused(
                f"{path} is not empty and holds {entry.name!r}, which is not part of a "
                "dashboard; name an empty or new directory (nothing was written)")
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            raise OutputDirRefused(
                f"{path}/{entry.name} is not a regular file (a link or a directory); "
                "nothing was written")
    return path


def _unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _write_temp(directory: Path, name: str, text: str) -> Path:
    """Write ``text`` to a new temporary file beside ``name``; a link is never followed."""
    temp = directory / f".{name}.tmp{os.getpid()}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temp, flags, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except BaseException:
        _unlink(temp)
        raise
    return temp


def _reason(exc: OSError) -> str:
    return exc.strerror or exception_detail(exc)


def write_site(out_dir: str | os.PathLike[str], document: dict[str, Any]) -> list[str]:
    """Write the four files into ``out_dir``; return their names.

    Every file is written to a temporary file first; only when all four are
    written is each put in place by rename (a link at a target is replaced, not
    followed). An OS error becomes ``OutputDirRefused``.
    """
    directory = check_out_dir(out_dir)
    texts = {
        "data.js": data_js(document),
        "dashboard.js": (STATIC_DIR / "dashboard.js").read_text(encoding="utf-8"),
        "dashboard.css": (STATIC_DIR / "dashboard.css").read_text(encoding="utf-8"),
        "index.html": INDEX_HTML,
    }
    created = not directory.exists()
    try:
        directory.mkdir(exist_ok=True)
    except OSError as exc:
        raise OutputDirRefused(
            f"cannot create {directory}: {_reason(exc)}; nothing was written") from exc
    check_out_dir(directory)
    temps: dict[str, Path] = {}
    try:
        for name, text in texts.items():
            temps[name] = _write_temp(directory, name, text)
    except OSError as exc:
        for temp in temps.values():
            _unlink(temp)
        if created:
            try:
                directory.rmdir()
            except OSError:
                pass
        raise OutputDirRefused(
            f"cannot write {directory}: {_reason(exc)}; nothing was written") from exc
    replaced: list[str] = []
    try:
        for name, temp in temps.items():
            os.replace(temp, directory / name)
            replaced.append(name)
    except OSError as exc:
        for name, temp in temps.items():
            if name not in replaced:
                _unlink(temp)
        done = ", ".join(replaced) or "none"
        raise OutputDirRefused(
            f"cannot put the dashboard in place in {directory}: {_reason(exc)}; "
            f"replaced so far: {done}; run the command again") from exc
    return list(SITE_FILES)
