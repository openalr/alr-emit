"""The installed alr-emit's version, as ``alr --version``, ``/alr-ctl`` and the
help screen show it: read from the installed package's metadata, the one source.
"""

from __future__ import annotations

import importlib.metadata

DISTRIBUTION = "alr-emit"
MARK = "OpenALR"
UNKNOWN = "unknown"


def installed_version() -> str:
    """The version of the installed ``alr-emit`` distribution; ``unknown`` when
    no metadata is installed (the package imported from a bare source tree)."""
    try:
        return importlib.metadata.version(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return UNKNOWN


def banner() -> str:
    """``alr-emit <version>``: the version as ``/alr-ctl`` and the help screen show it."""
    return f"{DISTRIBUTION} {installed_version()}"


def version_line() -> str:
    """``OpenALR alr-emit <version>``: what ``alr --version`` prints. The name is exactly
    ``OpenALR``: one word, that capitalisation."""
    return f"{MARK} {banner()}"
