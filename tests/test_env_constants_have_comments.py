"""Every ``ENV_*`` constant has a comment line directly above it.

The docs site's environment page takes a variable's description only from a
comment on the line directly above its ``ENV_*`` constant (no blank line
between); a constant without one shows only "Read by"."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "alr_emit"


def _names(target):
    """The names a binding target binds: a name, or each name inside a tuple,
    a list or a starred target (``ENV_A, ENV_B = ...``, ``*ENV_C, x = ...``)."""
    if isinstance(target, ast.Name):
        yield target
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            yield from _names(item)
    elif isinstance(target, ast.Starred):
        yield from _names(target.value)


def env_bindings(tree):
    """``(line, name)`` for every ``ENV_*`` name the module binds, wherever it sits:
    the module body, a module-level ``if`` or ``try``, a class or function body, by
    tuple unpacking, an augmented or annotated assignment, an assignment expression,
    a ``for`` (or ``async for``) target, ``import ... as ENV_X`` (or
    ``from ... import ... as ENV_X``), ``with ... as ENV_X`` and ``except ... as ENV_X``.
    A plain ``from m import ENV_X`` is not a binding of its own: it names a constant
    another module defines (and the walk checks it there)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr,
                               ast.For, ast.AsyncFor)):
            targets = [node.target]
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            targets = [item.optional_vars for item in node.items if item.optional_vars]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.asname and alias.asname.startswith("ENV_"):
                    yield alias.lineno, alias.asname
            continue
        elif isinstance(node, ast.ExceptHandler):
            if node.name and node.name.startswith("ENV_"):
                yield node.lineno, node.name
            continue
        else:
            continue
        for target in targets:
            for name in _names(target):
                if name.id.startswith("ENV_"):
                    yield name.lineno, name.id


def _env_constants():
    for path in sorted(PACKAGE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for lineno, name in sorted(env_bindings(ast.parse(source))):
            yield path.relative_to(PACKAGE.parent), lineno, name, lines


def test_there_are_env_constants_to_check():
    assert len(list(_env_constants())) >= 20


def test_the_walk_finds_every_module_body_constant():
    # Every ENV_* a walk of the module body alone finds (the 20 of today, at
    # least) is still found.
    found, body = set(), set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found |= {(path, lineno, name) for lineno, name in env_bindings(tree)}
        for node in tree.body:
            targets = (node.targets if isinstance(node, ast.Assign)
                       else [node.target] if isinstance(node, ast.AnnAssign) else [])
            body |= {(path, node.lineno, t.id) for t in targets
                     if isinstance(t, ast.Name) and t.id.startswith("ENV_")}
    assert len(body) >= 20
    assert body <= found


# Synthetic modules, one per form a module-body walk misses; each binds ENV_X.
ESCAPED_FORMS = {
    "module-level if": 'import os\nif os.name == "nt":\n    ENV_X = "X"\n',
    "module-level else": 'import os\nif os.name == "nt":\n    pass\nelse:\n    ENV_X = "X"\n',
    "module-level try": 'try:\n    ENV_X = "X"\nexcept ImportError:\n    pass\n',
    "module-level except": 'try:\n    import x\nexcept ImportError:\n    ENV_X = "X"\n',
    "tuple unpacking": 'ENV_X, OTHER = "X", "Y"\n',
    "list unpacking": '[OTHER, ENV_X] = "Y", "X"\n',
    "starred unpacking": '*ENV_X, OTHER = "X", "Y", "Z"\n',
    "nested unpacking": '(A, (B, ENV_X)) = 1, (2, "X")\n',
    "class body": 'class C:\n    ENV_X = "X"\n',
    "function body": 'def f():\n    ENV_X = "X"\n    return ENV_X\n',
    "method body": 'class C:\n    def m(self):\n        ENV_X = "X"\n',
    "with body": 'import contextlib\nwith contextlib.suppress(Exception):\n    ENV_X = "X"\n',
    "annotated in a function": 'def f():\n    ENV_X: str = "X"\n',
    "augmented": 'ENV_X = "X"\nENV_X += "Y"\n',
    "assignment expression": 'if (ENV_X := "X"):\n    pass\n',
    "for-loop target": 'for ENV_X in ("X",):\n    pass\n',
    "for-loop tuple target": 'for OTHER, ENV_X in [("Y", "X")]:\n    pass\n',
    "async for target": 'async def f(it):\n    async for ENV_X in it:\n        pass\n',
    "import as": 'import os as ENV_X\n',
    "from import as": 'from os import sep as ENV_X\n',
    "with as": 'import contextlib\nwith contextlib.nullcontext("X") as ENV_X:\n    pass\n',
    "with as tuple": 'import contextlib\nwith contextlib.nullcontext(("X", 1)) as (ENV_X, n):\n    pass\n',
    "async with as": 'async def f(cm):\n    async with cm as ENV_X:\n        pass\n',
    "except as": 'try:\n    pass\nexcept OSError as ENV_X:\n    pass\n',
}


def test_each_escaped_form_is_found():
    for form, source in ESCAPED_FORMS.items():
        names = {name for _line, name in env_bindings(ast.parse(source))}
        assert names == {"ENV_X"}, (form, names)


def test_each_escaped_form_is_found_on_its_own_line():
    source = ('import os as ENV_A\nfor ENV_B in ():\n    pass\n'
              'try:\n    pass\nexcept OSError as ENV_C:\n    pass\n'
              'with open(__file__) as ENV_D:\n    pass\n')
    assert sorted(env_bindings(ast.parse(source))) == [
        (1, "ENV_A"), (2, "ENV_B"), (6, "ENV_C"), (8, "ENV_D")]


def test_a_plain_import_of_another_modules_constant_is_not_a_binding():
    assert list(env_bindings(ast.parse("from alr_emit.paths import ENV_HOME\n"))) == []


def test_an_escaped_constant_is_checked_like_any_other():
    # Found in a class body, the constant is held to the same two rules: here
    # it has no comment above it and is not spelled at the start of its line.
    source = 'class C:\n    ENV_X = "X"\n'
    lines = source.splitlines()
    ((lineno, name),) = env_bindings(ast.parse(source))
    assert not lines[lineno - 2].strip().startswith("#")
    assert not lines[lineno - 1].startswith(f"{name} = ")


def test_each_env_constant_has_a_comment_directly_above():
    missing = []
    for rel, lineno, name, lines in _env_constants():
        above = lines[lineno - 2].strip() if lineno >= 2 else ""
        if not above.startswith("#") or len(above.lstrip("#").strip()) < 10:
            missing.append(f"{rel}:{lineno} {name}")
    assert missing == [], missing


def test_each_env_constant_is_spelled_name_space_equals_space_value():
    # The environment page's reader matches ``NAME = "VALUE"``: one space on
    # each side of ``=``, and a string value starts right after it.
    bad = []
    for rel, lineno, name, lines in _env_constants():
        line = lines[lineno - 1]
        head = f"{name} = "
        ok = line.startswith(head) and not line[len(head):].startswith(" ")
        if ok and line[len(head):][:1] in ("'", '"'):
            ok = line[len(head)] == '"'
        if not ok:
            bad.append(f"{rel}:{lineno} {line.strip()}")
    assert bad == [], bad
