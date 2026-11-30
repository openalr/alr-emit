"""Hostile FILE and DIRECTORY names, split by where a file system can hold them.

A test that writes a hostile name to disk uses ``for_this_os``: every name on
POSIX; on Windows only the names Windows can create. Windows refuses a file or
directory name holding ``" < > | * ? :`` or a C0 control character (an attempt is
``OSError [Errno 22]`` or ``WinError 123``), so an attack through such a name does
not exist there. Each test keeps at least one name legal everywhere that proves the
same property (markup characters, quotes, entities, template text, bidi and
zero-width characters); hostile CONTENT inside files stays fully hostile on every OS.
"""

from __future__ import annotations

import os

WINDOWS_REFUSES = '"<>|*?:'
POSIX_ONLY_REASON = ("Windows cannot create a file or directory name holding " + WINDOWS_REFUSES
                     + " or a C0 control character, so the attack does not exist there")


def windows_can_hold(name: str) -> bool:
    """Whether a Windows file system can create ``name`` as one path component."""
    return not any(c in WINDOWS_REFUSES or ord(c) < 0x20 for c in name)


def pick(posix_name: str, legal_name: str) -> str:
    """One hostile name for a file or directory: ``posix_name`` off Windows; on Windows
    ``legal_name``, which proves the same with characters Windows holds (U+0085 NEL,
    U+2028/U+2029 line and paragraph separators and U+009B CSI for the newline,
    carriage return and ESC a Windows name cannot hold)."""
    assert windows_can_hold(legal_name), legal_name
    return posix_name if os.name != "nt" else legal_name


def for_this_os(names) -> list[str]:
    """``names`` as this OS can write them: all of them off Windows; on Windows the
    ones it can hold (the rest are ``POSIX_ONLY_REASON``)."""
    names = list(names)
    return names if os.name != "nt" else [n for n in names if windows_can_hold(n)]
