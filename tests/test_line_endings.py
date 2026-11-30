"""Every tracked text file checks out with LF on every platform.

`.gitattributes` says `* text=auto eol=lf` and marks each tracked binary `-text`/`binary`. This
reads the repository through git only (the index and HEAD blobs, `git check-attr --stdin`), never
the working tree's own line endings.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from checkout_support import assert_git_is_this_tree, needs_checkout

ROOT = Path(__file__).resolve().parent.parent


def _git(*args: str, cwd: Path, input: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=120, check=True,
                          input=input, stdin=None if input is not None else subprocess.DEVNULL).stdout


def tracked(cwd: Path) -> list[str]:
    return [p.decode("utf-8", "surrogateescape") for p in _git("ls-files", "-z", cwd=cwd).split(b"\0") if p]


def _blob(path: str, cwd: Path) -> bytes:
    return _git("cat-file", "blob", f"HEAD:{path}", cwd=cwd)


def is_binary(data: bytes) -> bool:
    """A NUL byte or a non-UTF-8 byte sequence: not text."""
    if b"\0" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def binary_inventory(cwd: Path) -> list[str]:
    return [p for p in tracked(cwd) if is_binary(_blob(p, cwd))]


def text_with_cr(cwd: Path) -> list[str]:
    return [p for p in tracked(cwd) if b"\r" in _blob(p, cwd) and not is_binary(_blob(p, cwd))]


def attrs(paths: list[str], cwd: Path) -> dict[str, dict[str, str]]:
    out = _git("check-attr", "-z", "--stdin", "text", "eol", cwd=cwd,
               input=b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in paths))
    parts = out.split(b"\0")
    got: dict[str, dict[str, str]] = {}
    for i in range(0, len(parts) - 2, 3):
        path, attr, val = (x.decode("utf-8", "surrogateescape") for x in parts[i:i + 3])
        got.setdefault(path, {})[attr] = val
    return got


def attribute_problems(cwd: Path) -> list[str]:
    binaries = set(binary_inventory(cwd))
    paths = tracked(cwd)
    got = attrs(paths, cwd)
    problems = []
    for p in paths:
        text, eol = got[p]["text"], got[p]["eol"]
        if p in binaries:
            if text != "unset":
                problems.append(f"{p}: binary but text={text}")
        elif text not in ("set", "auto") or eol != "lf":
            problems.append(f"{p}: text file with text={text} eol={eol}")
    return problems


def _init_repo(path: Path, attributes: str) -> None:
    path.mkdir()
    for args in (("init", "-q"), ("config", "user.email", "nobody"), ("config", "user.name", "t"),
                 ("config", "core.autocrlf", "false")):
        _git(*args, cwd=path)
    (path / ".gitattributes").write_bytes(attributes.encode())


@needs_checkout
def test_every_tracked_file_has_the_right_attributes():
    assert_git_is_this_tree(ROOT)
    assert attribute_problems(ROOT) == []


@needs_checkout
def test_no_tracked_text_file_holds_a_cr_byte():
    assert_git_is_this_tree(ROOT)
    assert text_with_cr(ROOT) == []


def test_live_control_planted_crlf_file_is_caught(tmp_path):
    repo = tmp_path / "planted"
    _init_repo(repo, "* text=auto eol=lf\n")
    (repo / "bad.txt").write_bytes(b"one\r\ntwo\r\n")
    (repo / "blob.bin").write_bytes(b"\0\1\2\r\n")
    _git("add", "--", "bad.txt", "blob.bin", ".gitattributes", cwd=repo)
    # text=auto normalizes CRLF on add; a CRLF blob reaches HEAD only when the attribute does not
    # say text, so plant it past the filter to prove the scan sees a CR byte at HEAD.
    _git("-c", "core.autocrlf=false", "commit", "-q", "-m", "x", cwd=repo)
    assert text_with_cr(repo) == []  # normalized on add: nothing to catch
    raw = tmp_path / "raw"
    _init_repo(raw, "* -text\n")
    (raw / "bad.txt").write_bytes(b"one\r\ntwo\r\n")
    _git("add", "--", "bad.txt", ".gitattributes", cwd=raw)
    _git("commit", "-q", "-m", "x", cwd=raw)
    assert text_with_cr(raw) == ["bad.txt"]
    assert any("bad.txt" in p for p in attribute_problems(raw))
    assert binary_inventory(repo) == ["blob.bin"]
    # blob.bin is an undeclared binary: no `-text` rule names it, so the guard refuses it ...
    assert attribute_problems(repo) == ["blob.bin: binary but text=auto"]
    # ... and the same binary passes once its own rule is committed
    (repo / ".gitattributes").write_bytes(b"* text=auto eol=lf\nblob.bin -text\n")
    _git("add", "--", ".gitattributes", cwd=repo)
    _git("commit", "-q", "-m", "rule the binary", cwd=repo)
    assert attribute_problems(repo) == []
