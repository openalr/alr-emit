"""``alr trust``: trust a repository's project file by the SHA-256 of its bytes.

Under ``repo_settings = "ask"`` (the default) a project file
(``.alr/config.toml``) applies only when the user config's
``[trusted_projects]`` table holds its path with the SHA-256 of its bytes.
``alr trust [PATH]`` writes that record (``{path, sha256, trusted_at}``),
``alr trust --revoke PATH`` removes it and ``alr trust --list`` shows them.
A changed file (a new hash) is untrusted again until it is trusted again.

The record is ``t_<16 hex> = ['<path>', '<sha256>', '<trusted_at>']`` in
the one ``[trusted_projects]`` table, a flat key and a one-line array of
literal strings, so the stdlib-free TOML reader (Python 3.10) reads it as
tomllib does. A path the record cannot hold that way (one with a ``'`` or a
control character) is refused; it is never written in another form.

The bytes trusted are kept beside alr's state (``<state>/trusted/<sha256>``)
so that ``alr check`` can say which keys changed when the file changes. The
emitters never prompt, never read stdin and never write a record: only this
command, run by the person on their terminal, trusts a file.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

from . import config as cf
from . import paths
from .atomicfile import write_atomic
from .display import clean, refusal_text
from .session import now_iso


class TrustError(ValueError):
    """``alr trust`` cannot do what was asked; nothing was changed."""


def target(path: str | os.PathLike[str] | None, cwd: str | os.PathLike[str] | None,
           env: Mapping[str, str]) -> Path:
    """The project file ``alr trust`` acts on, spelled as ``load_config``
    finds it: ``PATH`` is a repository directory or its ``.alr/config.toml``;
    no ``PATH`` is the project file found from the working directory."""
    if path is None:
        found = cf.project_config_path(cwd, env)
        if found is None:
            raise TrustError("no project config (.alr/config.toml) here or in a parent "
                             "directory up to the repository root")
        return found
    given = Path(path)
    if given.name == "config.toml" and given.parent.name == ".alr":
        root = given.parent.parent
    else:
        root = given
    try:
        root = root.resolve()
    except OSError as exc:
        raise TrustError(f"{clean(str(path))} cannot be resolved") from exc
    found = root / ".alr" / "config.toml"
    if not found.is_file():
        raise TrustError(f"no project config at {clean(str(found))}")
    return found


def _snapshot_dir(env: Mapping[str, str]) -> Path:
    return paths.state_root(env) / "trusted"


def snapshot(sha256: str, env: Mapping[str, str]) -> bytes | None:
    """The bytes trusted under ``sha256`` (kept by ``alr trust``), else None."""
    if not cf._SHA256.fullmatch(sha256):
        return None
    try:
        with open(_snapshot_dir(env) / sha256, "rb") as fh:
            data = fh.read(cf.PROJECT_FILE_MAX_BYTES + 1)
    except OSError:
        return None
    return data if cf.file_sha256(data) == sha256 else None


def _holdable(path: str) -> bool:
    """``path`` can be a TOML literal string the stdlib-free reader reads back."""
    return "'" not in path and all(ord(ch) >= 32 and ord(ch) != 127 for ch in path)


def _without_table(text: str) -> list[str]:
    """``text``'s lines without the ``[trusted_projects]`` table (its header
    and every line up to the next table header)."""
    out, inside = [], False
    for line in text.splitlines():
        head = cf._strip_comment(line)
        if head.startswith("["):
            inside = head.strip("[]").strip() == cf.TRUST_TABLE
            if inside:
                continue
        if not inside:
            out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def render(records: Mapping[str, tuple[str, str]], text: str) -> str:
    """The user config ``text`` with its trust table replaced by ``records``."""
    lines = _without_table(text)
    if records:
        if lines:
            lines.append("")
        lines.append(f"[{cf.TRUST_TABLE}]")
        for path, (sha, at) in sorted(records.items()):
            lines.append(f"{cf.trust_key(path)} = ['{path}', '{sha}', '{at}']")
    return "\n".join(lines) + "\n" if lines else ""


def _without(parsed: Mapping[str, Any]) -> dict[str, Any]:
    """A parsed user config without its trust table: what the user wrote."""
    return {k: v for k, v in parsed.items() if k != cf.TRUST_TABLE}


def _write(env: Mapping[str, str], records: Mapping[str, tuple[str, str]]) -> Path:
    """Write the user config with ``records`` as its trust table, and prove
    it reads back to exactly those records; else leave it as it was."""
    user_path = cf.user_config_path(env)
    try:
        before = user_path.read_bytes()
    except FileNotFoundError:
        before = None
    except OSError as exc:
        raise TrustError(f"the user config {clean(str(user_path))} cannot be read") from exc
    try:
        text = before.decode("utf-8-sig") if before is not None else ""
        # This interpreter's reader (tomllib on 3.11+, the stdlib-free one on
        # 3.10): a config it reads can take a trust record.
        old = cf.parse_toml_bytes(before or b"", user_path)
    except (UnicodeDecodeError, cf.ConfigError) as exc:
        raise TrustError(f"the user config {clean(str(user_path))} is not readable TOML; "
                         "fix it first") from exc
    after = render(records, text)
    try:
        parsed = cf.parse_toml_bytes(after.encode("utf-8"), user_path)
        # The table's own lines read the same in the stdlib-free reader, so a
        # 3.10 interpreter reads the same records (the rest of the file is the
        # user's, and only this interpreter's reader is asked to read it).
        minimal = cf.parse_toml_minimal(render(records, ""))
    except cf.ConfigError as exc:
        raise TrustError("the trust record cannot be written so that every reader reads "
                         "it the same; nothing changed") from exc
    if (cf.trust_records(parsed) != dict(records) or cf.trust_records(minimal) != dict(records)
            or _without(parsed) != _without(old)):
        raise TrustError("the trust record does not read back as written; nothing changed")
    paths.make_private_dirs(user_path.parent)
    write_atomic(user_path, after.encode("utf-8"), mode=paths.PRIVATE_FILE_MODE)
    return user_path


def _current(env: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    try:
        return cf.trust_records(cf.load_toml(cf.user_config_path(env)))
    except cf.ConfigError as exc:
        raise TrustError("the user config is not readable TOML; fix it first") from exc


def summary_lines(path: Path, cfg: cf.Config | None, parsed: dict[str, Any] | None,
                  refused: list[str], modes: Mapping[str, str] | None = None) -> list[str]:
    """The prompt text: the file, what it would set, the routes the user's
    ``[routing]`` table (``modes``) would take from it, and what is refused."""
    lines = [f"alr: this repository has project settings: {clean(str(path))}"]
    if parsed:
        split = _default_tags(parsed)
        # Only the default_tags the load would apply are shown; the rest are listed as
        # refused below (a malformed value is shown as it is: the load refuses it whole).
        facts = {k: (split[0] if k == "default_tags" and split is not None else v)
                 for k, v in parsed.items() if k in cf.PROJECT_FACTS}
        if split is not None and not split[0]:
            del facts["default_tags"]
        shown = "; ".join(f"{clean(k)} = {cf.attempt_text(v)}" for k, v in facts.items())
        if shown:
            lines.append("  " + shown)
        routes = "; ".join(f"{clean(k)} = {cf.route_text(v)}"
                           for k, v in parsed.items() if k in _routed(modes))
        if routes:
            lines.append("  routes, if within your [routing] limits: " + routes)
    if refused:
        lines.append("  refused (a repository may not set these): "
                     + clean(cf.name_list(refused)))
    return lines


def _routed(modes: Mapping[str, str] | None) -> set[str]:
    """The routing keys the user's ``[routing]`` table takes from a project file."""
    return {k for k, mode in (modes or {}).items() if mode == cf.ROUTE_FROM_PROJECT}


def file_summary(path: Path, data: bytes,
                 modes: Mapping[str, str] | None = None) -> list[str]:
    """``summary_lines`` for the project file ``path`` holding ``data``."""
    try:
        parsed = cf.parse_toml_bytes(data, path)
    except cf.ConfigError:
        return [f"alr: this repository has project settings: {clean(str(path))}",
                "  it is not readable TOML: it would contribute nothing"]
    return summary_lines(path, None, parsed, refused_names(parsed, modes), modes)


def refused_names(parsed: Mapping[str, Any],
                  modes: Mapping[str, str] | None = None) -> list[str]:
    """The names in a project file the trust question lists as refused: every
    name that is not a project fact, except a user-only table (``[projects]``),
    which ``Config.notes`` names once instead, and a routing key the user's
    ``[routing]`` table (``modes``) takes from a project file."""
    routed = _routed(modes)
    names = [k for k in parsed if k not in cf.PROJECT_FACTS and k not in cf.USER_ONLY_TABLES
             and k not in routed]
    split = _default_tags(parsed)
    if split is not None and split[1]:
        # the default_tags a repository may not set (an effort: tag, say), by entry number
        numbers = [n for n, _tag in split[1]]
        names.append(f"default_tags entr{'ies' if len(numbers) != 1 else 'y'} "
                     + " ".join(str(n) for n in numbers[:8]) + (" ..." if len(numbers) > 8 else ""))
    return names


def _default_tags(parsed: Mapping[str, Any]) -> tuple[list[str], list[tuple[int, str]]] | None:
    """A project file's ``default_tags`` as the load splits it (``config.project_default_tags``):
    the tags it would apply and the ones it refuses, or None when the file sets none or sets
    a value that is not a list of strings."""
    if "default_tags" not in parsed:
        return None
    try:
        tags = cf._coerce("default_tags", parsed["default_tags"], "project")
    except cf.ConfigError:
        return None
    kept, outside, invalid = cf.project_default_tags(tags)
    return kept, sorted(outside + invalid)


def trust(path: Path, env: Mapping[str, str], out: TextIO, *, yes: bool,
          ask: Callable[[str], str] | None = None) -> int:
    """Trust ``path`` by the SHA-256 of its bytes now."""
    if not _holdable(str(path)):
        raise TrustError("this path holds a ' or a control character, which the trust record "
                         "cannot hold; nothing changed")
    try:
        data = cf.read_project_bytes(path)
    except cf.ConfigError as exc:
        raise TrustError(f"{clean(str(path))} cannot be read") from exc
    sha = cf.file_sha256(data)
    out.writelines(line + "\n" for line in file_summary(path, data, cf.user_routing_modes(env)))
    if not yes:
        if ask is None:
            raise TrustError("not a terminal: run alr trust --yes to trust without the question")
        answer = ask(f"Trust it (sha256 {sha[:16]})? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            out.write("not trusted; nothing changed\n")
            return 1
    records = _current(env)
    records[str(path)] = (sha, now_iso())
    _write(env, records)
    try:
        directory = _snapshot_dir(env)
        paths.make_private_dirs(directory)
        write_atomic(directory / sha, data, mode=paths.PRIVATE_FILE_MODE)
    except OSError:
        pass                     # only alr check's list of changed keys needs it
    out.write(f"trusted {clean(str(path))} (sha256 {sha[:16]}); a changed file is "
              "untrusted again\n")
    return 0


def revoke(path: Path, env: Mapping[str, str], out: TextIO) -> int:
    records = _current(env)
    if str(path) not in records:
        out.write(f"not trusted: {clean(str(path))}; nothing changed\n")
        return 1
    del records[str(path)]
    _write(env, records)
    out.write(f"revoked: {clean(str(path))} is untrusted\n")
    return 0


def state_of(path: str, sha: str) -> str:
    """``trusted`` when the file at ``path`` still has the bytes trusted,
    ``changed`` when it does not, ``missing`` when it cannot be read."""
    try:
        data = cf.read_project_bytes(Path(path))
    except cf.ConfigError:
        return "missing"
    return "trusted" if cf.file_sha256(data) == sha else "changed"


def list_lines(env: Mapping[str, str]) -> list[str]:
    records = _current(env)
    if not records:
        return ["no trusted project files"]
    return [f"{clean(path)}  sha256 {sha[:16]}  trusted_at {clean(at)}  ({state_of(path, sha)})"
            for path, (sha, at) in sorted(records.items())]


def changes(old: bytes | None, new: dict[str, Any] | None) -> tuple[list[str], list[str],
                                                                       list[str]] | None:
    """The keys added, removed and changed from the trusted bytes ``old`` to
    the file as parsed now, or None when the trusted bytes are not kept. A
    user-only table (``[projects]``) is never listed: ``Config.notes`` names
    it once instead."""
    if old is None or new is None:
        return None
    try:
        before = cf.parse_toml_bytes(old, Path("trusted"))
    except cf.ConfigError:
        before = {}
    before = {k: v for k, v in before.items() if k not in cf.USER_ONLY_TABLES}
    new = {k: v for k, v in new.items() if k not in cf.USER_ONLY_TABLES}
    added = sorted(k for k in new if k not in before)
    removed = sorted(k for k in before if k not in new)
    changed = sorted(k for k in new if k in before and new[k] != before[k])
    return added, removed, changed


def cmd_trust(args: Any, out: TextIO) -> int:
    """``alr trust [PATH] | --revoke PATH | --list``."""
    env = os.environ
    try:
        cwd: str | None = os.getcwd()
    except OSError:
        cwd = None
    try:
        if args.list:
            if args.path or args.revoke:
                raise TrustError("--list takes no PATH and no --revoke")
            out.writelines(line + "\n" for line in list_lines(env))
            return 0
        if args.revoke:
            return revoke(target(args.revoke, cwd, env), env, out)
        ask = input if (sys.stdin.isatty() and sys.stdout.isatty()) else None
        return trust(target(args.path, cwd, env), env, out, yes=args.yes, ask=ask)
    except TrustError as exc:
        print(f"alr: trust: {refusal_text(exc)}", file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        out.write("\nnot trusted; nothing changed\n")
        return 1


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "trust", help="trust a repository's project settings (.alr/config.toml) by their "
                      "SHA-256, or --revoke or --list the trusted ones",
        description=("Trust a repository's project file (.alr/config.toml): its project "
                     "facts apply only while its bytes keep the SHA-256 recorded here. "
                     "PATH is the repository (default: the one you are in)."))
    p.add_argument("path", nargs="?", metavar="PATH",
                   help="the repository directory or its .alr/config.toml")
    p.add_argument("--revoke", metavar="PATH", help="remove the trust record of PATH")
    p.add_argument("--list", action="store_true", help="list the trusted project files")
    p.add_argument("--yes", action="store_true", help="trust without asking")
    p.set_defaults(func=cmd_trust)
