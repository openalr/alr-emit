"""``alr prices reset``: remove the stored books, so the bundled one is used again.

What it removes is proved from the file tree: every path under the test's
directory, with each file's hash, before and after. It removes only what
the store writes (each stored book and its ``.sig``, by the names
``prices_update.stored_name`` gives them), in the price-book directory,
and never follows a link. All books here are synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
from pathlib import Path

import pytest

import older_price_book
from alr_emit.viewer import cli, prices_update, pricesig
from alr_emit.viewer.pricebook import load_price_book

VECTORS = Path(__file__).resolve().parent / "pricebook_vectors"
BOOK = (VECTORS / "test-book.json").read_bytes()
SIG = (VECTORS / "test-book.json.sig").read_bytes()
RFC_TEST_1_PUBLIC = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="
BUNDLED_IN_USE = "in use: alr-prices/0.2 as of 2026-10-12 (bundled pricebook.json)"


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture(autouse=True)
def prices_dir(tmp_path, monkeypatch):
    path = tmp_path / "stored-prices"
    monkeypatch.setenv("ALR_EMIT_PRICES_DIR", str(path))
    older_price_book.use_older_bundled_book(monkeypatch, globals())
    return path


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any fetch or socket connection fails the test: reset opens no network connection."""
    calls = []

    def refuse(*args, **kwargs):
        calls.append(args)
        raise AssertionError(f"network use during reset: {args!r}")

    monkeypatch.setattr(prices_update, "fetch", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    return calls


@pytest.fixture
def trusted(monkeypatch):
    monkeypatch.setattr(pricesig, "TRUSTED_KEYS", (RFC_TEST_1_PUBLIC,))


def tree(root: Path) -> dict[str, str]:
    """Every path under ``root`` (links not followed): ``dir``, ``link``, or a file's SHA-256."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            found[rel] = "link"
        elif path.is_dir():
            found[rel] = "dir"
        else:
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _store_signed(prices_dir):
    prices_dir.mkdir(parents=True, exist_ok=True)
    (prices_dir / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    (prices_dir / "alr-prices-2026-11-12.json.sig").write_bytes(SIG)


def _store_01(prices_dir, as_of):
    prices_dir.mkdir(parents=True, exist_ok=True)
    book = older_price_book.book_data(as_of, "alr-prices/0.1")
    (prices_dir / f"alr-prices-{as_of}.json").write_bytes(json.dumps(book).encode("utf-8"))


def _symlink(link: Path, target: Path, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot make a symbolic link here ({exc})")


# ------------------------------------------------------------ removes the store's own files

def test_reset_removes_each_stored_book_signed_or_not_and_prints_each_path(trusted, prices_dir,
                                                                           tmp_path):
    _store_signed(prices_dir)
    _store_01(prices_dir, "2026-12-01")         # unsigned: refused, not in use, still removed
    assert load_price_book().as_of == "2026-11-12"
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out.splitlines() == [
        f"removed {prices_dir / 'alr-prices-2026-11-12.json'}",
        f"removed {prices_dir / 'alr-prices-2026-11-12.json.sig'}",
        f"removed {prices_dir / 'alr-prices-2026-12-01.json'}",
        BUNDLED_IN_USE,
    ]
    assert tree(tmp_path) == {"stored-prices": "dir"}
    assert load_price_book().origin == "bundled pricebook.json"


def test_reset_keeps_every_other_file_byte_for_byte(trusted, prices_dir, tmp_path):
    _store_signed(prices_dir)
    others = {
        "notes.txt": b"synthetic note\n",
        "tmpq1w2e3.tmp": b"a temporary file\n",
        "alr-prices-2026-11-12.json.bak": b"a copy\n",
        "alr-prices-latest.json": b"{}",
        "ALR-PRICES-2026-11-12.JSON.txt": b"x",
        "alr-prices-2026-11-12.json.sig.old": b"y",
    }
    for name, data in others.items():
        (prices_dir / name).write_bytes(data)
    (prices_dir / "alr-prices-2026-01-01.json").mkdir()          # a directory with a book's name
    (prices_dir / "alr-prices-2026-01-01.json" / "inner.txt").write_bytes(b"z")
    (tmp_path / "alr-prices-2026-11-13.json").write_bytes(BOOK)  # outside the directory
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out.splitlines() == [
        f"removed {prices_dir / 'alr-prices-2026-11-12.json'}",
        f"removed {prices_dir / 'alr-prices-2026-11-12.json.sig'}",
        f"kept {prices_dir / 'alr-prices-2026-01-01.json'} (not a regular file)",
        BUNDLED_IN_USE,
    ]
    expected = dict(before)
    del expected["stored-prices/alr-prices-2026-11-12.json"]
    del expected["stored-prices/alr-prices-2026-11-12.json.sig"]
    assert tree(tmp_path) == expected


def test_the_names_reset_removes_are_the_names_the_store_gives(trusted, prices_dir, monkeypatch):
    """The control: what ``alr prices import`` stores, ``alr prices reset`` removes, and no more."""
    mirror = prices_dir.parent / "mirror"
    mirror.mkdir()
    (mirror / "book.json").write_bytes(BOOK)
    (mirror / "book.json.sig").write_bytes(SIG)
    assert run("prices", "import", str(mirror / "book.json"))[0] == 0
    stored = sorted(p.name for p in prices_dir.iterdir())
    assert stored == [prices_update.stored_name("2026-11-12"),
                      prices_update.stored_name("2026-11-12") + ".sig"]
    assert all(prices_update.STORED_NAME_RE.fullmatch(name) for name in stored)
    assert run("prices", "reset")[0] == 0
    assert list(prices_dir.iterdir()) == []
    assert sorted(p.name for p in mirror.iterdir()) == ["book.json", "book.json.sig"]


# ------------------------------------------------------------ nothing stored

@pytest.mark.parametrize("exists", [False, True])
def test_with_nothing_stored_reset_says_so_and_exits_0(prices_dir, tmp_path, exists):
    if exists:
        prices_dir.mkdir()
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0
    assert out == f"no stored price books in {prices_dir}; nothing removed\n"
    assert tree(tmp_path) == before                      # no directory created either


# ------------------------------------------------------------ links are never followed

def test_a_link_with_a_stored_books_name_is_kept_and_its_target_untouched(prices_dir, tmp_path):
    prices_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "alr-prices-2026-11-12.json").write_bytes(BOOK)
    _symlink(prices_dir / "alr-prices-2026-11-12.json", outside / "alr-prices-2026-11-12.json")
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out.splitlines() == [
        f"kept {prices_dir / 'alr-prices-2026-11-12.json'} (not a regular file)",
        f"no stored price books in {prices_dir}; nothing removed",
    ]
    assert tree(tmp_path) == before


# ------------------------------------------------------------ what reset leaves is never read

def test_a_signed_book_under_another_name_is_not_read_and_reset_leaves_it(trusted, prices_dir,
                                                                          tmp_path):
    """The reader reads only the names the store gives, the names reset removes."""
    prices_dir.mkdir()
    (prices_dir / "other.json").write_bytes(BOOK)
    (prices_dir / "other.json.sig").write_bytes(SIG)
    assert load_price_book().origin == "bundled pricebook.json"
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out == f"no stored price books in {prices_dir}; nothing removed\n"
    assert tree(tmp_path) == before
    shown = run("prices", "show")[1].splitlines()
    assert shown[0].endswith("(bundled pricebook.json)")
    assert shown[1] == "source: bundled (shipped with this release)"


@pytest.mark.parametrize("suffix", ["X", ".bak", "~", ".json"])
def test_a_signed_book_under_a_near_name_is_not_read_and_reset_leaves_it(trusted, prices_dir,
                                                                         tmp_path, suffix):
    """A signed ``alr-prices-YYYY-MM-DD.json<suffix>``: the store's name and more. The reader
    takes the WHOLE name (``fullmatch``), as reset does, so it reads no such book."""
    prices_dir.mkdir()
    name = f"alr-prices-2026-11-12.json{suffix}"
    (prices_dir / name).write_bytes(BOOK)
    (prices_dir / f"{name}.sig").write_bytes(SIG)          # a signature that verifies
    assert load_price_book().origin == "bundled pricebook.json"
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out == f"no stored price books in {prices_dir}; nothing removed\n"
    assert tree(tmp_path) == before
    shown = run("prices", "show")[1].splitlines()
    assert shown[1] == "source: bundled (shipped with this release)"
    assert not any(name in line for line in shown)


def test_a_kept_link_with_a_stored_books_name_is_not_read(trusted, prices_dir, tmp_path):
    prices_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "book.json").write_bytes(BOOK)
    (outside / "book.json.sig").write_bytes(SIG)
    link = prices_dir / "alr-prices-2026-11-12.json"
    _symlink(link, outside / "book.json")
    _symlink(prices_dir / "alr-prices-2026-11-12.json.sig", outside / "book.json.sig")
    assert load_price_book().origin == "bundled pricebook.json"
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out.splitlines()[-1] == f"no stored price books in {prices_dir}; nothing removed"
    assert tree(tmp_path) == before
    shown = run("prices", "show")[1].splitlines()
    assert shown[0].endswith("(bundled pricebook.json)")
    assert shown[1] == "source: bundled (shipped with this release)"
    assert (f"refused, not in use: stored price book skipped ({link}: not a regular file)"
            in shown)


def test_a_price_book_directory_that_is_a_link_is_refused(prices_dir, tmp_path, capsys):
    real = tmp_path / "elsewhere"
    _store_signed(real)
    _symlink(prices_dir, real, directory=True)
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert f"refusing {prices_dir}: the price-book directory is a link; nothing removed" in err
    assert tree(tmp_path) == before
    assert sorted(p.name for p in real.iterdir()) == [
        "alr-prices-2026-11-12.json", "alr-prices-2026-11-12.json.sig"]


# ------------------------------------------------------------ refusals

def test_a_directory_that_cannot_be_listed_is_refused(trusted, prices_dir, tmp_path, capsys,
                                                      monkeypatch):
    _store_signed(prices_dir)
    real_scandir = os.scandir

    def unlistable(path=None):
        if path is not None and Path(path) == prices_dir:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path) if path is not None else real_scandir()

    before = tree(tmp_path)
    monkeypatch.setattr(prices_update.os, "scandir", unlistable)
    code, out = run("prices", "reset")
    monkeypatch.undo()
    err = capsys.readouterr().err
    assert code == 1 and out == ""
    assert f"alr: cannot list {prices_dir} (PermissionError" in err, err
    assert err.rstrip().endswith("; nothing removed"), err
    assert tree(tmp_path) == before


def test_a_file_that_cannot_be_removed_stops_reset_after_naming_what_went(trusted, prices_dir,
                                                                          tmp_path, capsys,
                                                                          monkeypatch):
    """Each removal is printed as it happens, so a failure part way leaves an exact record."""
    _store_signed(prices_dir)
    book = prices_dir / "alr-prices-2026-11-12.json"
    sig = prices_dir / "alr-prices-2026-11-12.json.sig"
    real_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name.endswith(".sig"):
            raise PermissionError(13, "Permission denied", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    code, out = run("prices", "reset")
    monkeypatch.undo()
    err = capsys.readouterr().err
    assert code == 1
    assert out == f"removed {book}\n"                   # printed before the failure
    assert f"alr: cannot remove {sig} (PermissionError" in err, err
    assert tree(tmp_path) == {"stored-prices": "dir",
                              "stored-prices/alr-prices-2026-11-12.json.sig":
                                  hashlib.sha256(SIG).hexdigest()}


def test_a_name_with_digits_of_another_script_is_not_a_stored_book(trusted, prices_dir,
                                                                    tmp_path):
    """The store's names use ASCII digits only; ``\\d`` alone would match any script's digits."""
    def digits(text):
        return "".join(chr(0x0660 + int(c)) if c.isdigit() else c for c in text)

    prices_dir.mkdir()
    other = prices_dir / ("alr-prices-" + digits("2026-11-12") + ".json")
    other.write_bytes(BOOK)
    (prices_dir / (other.name + ".sig")).write_bytes(SIG)
    assert load_price_book().origin == "bundled pricebook.json"
    before = tree(tmp_path)
    code, out = run("prices", "reset")
    assert code == 0, out
    assert out == f"no stored price books in {prices_dir}; nothing removed\n"
    assert tree(tmp_path) == before


def test_the_reset_command_catches_its_own_refusal_by_name():
    """Only ``ResetRefused`` is turned into reset's refusal, not every update refusal."""
    import ast
    import inspect

    tree_ = ast.parse(inspect.getsource(cli.cmd_prices_reset))
    caught = {ast.unparse(handler.type) for handler in ast.walk(tree_)
              if isinstance(handler, ast.ExceptHandler)}
    assert caught == {"prices_update.ResetRefused"}


def test_reset_opens_no_network_connection(trusted, prices_dir, no_network):
    _store_signed(prices_dir)
    assert run("prices", "reset")[0] == 0
    assert no_network == []


# ------------------------------------------------------------ help and the module usage

def test_help_and_usage_name_reset(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["prices", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "{show,update,import,reset,local}" in text
    assert "remove the stored price books, so the bundled one is used again (no network)" in text
    assert "'reset' removes the stored books (each book and its .sig, nothing else)" in text
    assert "alr prices reset" in cli.__doc__
    assert "removes the stored books; the bundled one is used again" in cli.__doc__
