"""Minimal, style-preserving edits to a JSON text.

The kit adds and removes entries in files people format by hand. Re-
serializing the whole file would rewrite every line (indent, inline
objects, CRLF, non-ASCII escapes), so the change would be lost in the
diff and an uninstall could not give the file back as it was. This
module edits the TEXT instead: it parses the document keeping each
value's character span, and splices in (or cuts out) just the entry,
written in the file's own indent and newline style.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

# ASCII: JSON numbers are ASCII digits; another script's digit is "unexpected character".
_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?", re.ASCII)
_WS = " \t\r\n"


class JsonEditError(ValueError):
    """The text is not a JSON document this module can edit."""


@dataclass
class Node:
    kind: str                     # "object" | "array" | "scalar"
    start: int                    # index of the first character
    end: int                      # index just past the last character
    value: Any = None             # scalars: the decoded value
    members: list[tuple[str, "Node"]] = field(default_factory=list)   # objects
    items: list["Node"] = field(default_factory=list)                 # arrays

    def get(self, key: str) -> "Node | None":
        for name, node in self.members:
            if name == key:
                return node
        return None


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] in _WS:
            self.pos += 1

    def fail(self, what: str) -> JsonEditError:
        return JsonEditError(f"{what} at character {self.pos}")

    def string(self) -> tuple[str, int, int]:
        start = self.pos
        try:
            value, end = json.decoder.scanstring(self.text, self.pos + 1)
        except ValueError as exc:
            raise self.fail("bad string") from exc
        self.pos = end
        return value, start, end

    def value(self) -> Node:
        self.ws()
        if self.pos >= len(self.text):
            raise self.fail("unexpected end")
        ch = self.text[self.pos]
        start = self.pos
        if ch == "{":
            node = Node("object", start, start)
            self.pos += 1
            self.ws()
            if self.text.startswith("}", self.pos):
                self.pos += 1
            else:
                while True:
                    self.ws()
                    if not self.text.startswith('"', self.pos):
                        raise self.fail("expected a key")
                    key, _, _ = self.string()
                    self.ws()
                    if not self.text.startswith(":", self.pos):
                        raise self.fail("expected ':'")
                    self.pos += 1
                    node.members.append((key, self.value()))
                    self.ws()
                    if self.text.startswith(",", self.pos):
                        self.pos += 1
                        continue
                    if self.text.startswith("}", self.pos):
                        self.pos += 1
                        break
                    raise self.fail("expected ',' or '}'")
            node.end = self.pos
            return node
        if ch == "[":
            node = Node("array", start, start)
            self.pos += 1
            self.ws()
            if self.text.startswith("]", self.pos):
                self.pos += 1
            else:
                while True:
                    node.items.append(self.value())
                    self.ws()
                    if self.text.startswith(",", self.pos):
                        self.pos += 1
                        continue
                    if self.text.startswith("]", self.pos):
                        self.pos += 1
                        break
                    raise self.fail("expected ',' or ']'")
            node.end = self.pos
            return node
        if ch == '"':
            value, s, e = self.string()
            return Node("scalar", s, e, value)
        for literal, value in (("true", True), ("false", False), ("null", None)):
            if self.text.startswith(literal, self.pos):
                self.pos += len(literal)
                return Node("scalar", start, self.pos, value)
        match = _NUMBER.match(self.text, self.pos)
        if match:
            self.pos = match.end()
            return Node("scalar", start, self.pos, json.loads(match.group()))
        raise self.fail("unexpected character")


def parse(text: str) -> Node:
    """The document's root value, with spans. A leading BOM is skipped."""
    parser = _Parser(text)
    if text.startswith("\ufeff"):
        parser.pos = 1
    root = parser.value()
    parser.ws()
    if parser.pos != len(text):
        raise parser.fail("text after the document")
    return root


@dataclass
class Style:
    newline: str
    unit: str          # one level of indent


def detect_style(text: str) -> Style:
    newline = "\r\n" if "\r\n" in text else "\n"
    indents = [m.group(1) for m in re.finditer(r"\n([ \t]+)\S", text)]
    if any(i.startswith("\t") for i in indents):
        unit = "\t"
    else:
        sizes = [len(i) for i in indents if i]
        unit = " " * min(sizes) if sizes else "  "
    return Style(newline, unit)


def _line_indent(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    match = re.match(r"[ \t]*", text[line_start:pos])
    return match.group() if match else ""


def _multiline(text: str, node: Node) -> bool:
    return "\n" in text[node.start:node.end]


def render(value: Any, style: Style, indent: str, inline: bool) -> str:
    """``value`` as JSON in the file's style, its first line at ``indent``."""
    if inline:
        return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
    lines = json.dumps(value, ensure_ascii=False, indent=style.unit).split("\n")
    return style.newline.join([lines[0], *(indent + line for line in lines[1:])])


def _first_child_start(text: str, container: Node) -> int:
    if container.kind == "object":
        return _key_start(text, container, container.members[0][1])
    return container.items[0].start


def _first_child_end(container: Node) -> int:
    return container.members[0][1].end if container.kind == "object" else container.items[0].end


def _insert(text: str, container: Node, piece_for, style: Style) -> str:
    """Splice one new child (built by ``piece_for(indent, inline)``) in as the FIRST child.

    First, so no existing line changes: the new child brings its own comma,
    and a diff shows only added lines. It is written on one line when its
    siblings are, otherwise as an indented block.
    """
    children = container.members if container.kind == "object" else container.items
    if children:
        first = _first_child_start(text, container)
        if not _multiline(text, container):
            return text[:first] + piece_for("", True) + ", " + text[first:]
        indent = _line_indent(text, first)
        one_line = "\n" not in text[first:_first_child_end(container)]
        return (text[:first] + piece_for(indent, one_line) + "," + style.newline + indent
                + text[first:])
    if "\n" not in text:                      # a one-line file stays one line
        return text[:container.start + 1] + piece_for("", True) + text[container.start + 1:]
    close_indent = _line_indent(text, container.start)
    child_indent = close_indent + style.unit
    return (text[:container.start + 1] + style.newline + child_indent
            + piece_for(child_indent, False) + style.newline + close_indent
            + text[container.end - 1:])


def _child_start(text: str, container: Node, first: Node) -> int:
    """Where the first child's line content starts (its key, for an object member)."""
    if container.kind == "object":
        return _key_start(text, container, first)
    return first.start


def _key_start(text: str, container: Node, value: Node) -> int:
    colon = text.rfind(":", container.start, value.start)
    quote_end = text.rfind('"', container.start, colon)
    pos = quote_end - 1
    while pos > container.start:
        if text[pos] == '"' and text[pos - 1] != "\\":
            return pos
        pos -= 1
    return container.start + 1


def add_member(text: str, obj: Node, key: str, value: Any, style: Style) -> str:
    key_json = json.dumps(key, ensure_ascii=False)
    return _insert(text, obj,
                   lambda indent, inline: key_json + ": " + render(value, style, indent, inline),
                   style)


def append_item(text: str, arr: Node, value: Any, style: Style) -> str:
    return _insert(text, arr, lambda indent, inline: render(value, style, indent, inline), style)


def remove_child(text: str, container: Node, index: int) -> str:
    """Cut child ``index`` out of ``container`` with one separating comma.

    The exact inverse of ``_insert``: a first child goes with the gap up to
    the next one; a later child goes with the gap after the previous one;
    an only child leaves ``{}`` / ``[]``.
    """
    if container.kind == "object":
        spans = [(_key_start(text, container, node), node.end) for _, node in container.members]
    else:
        spans = [(node.start, node.end) for node in container.items]
    start, end = spans[index]
    if len(spans) == 1:
        return text[:container.start + 1] + text[container.end - 1:]
    if index == 0:
        return text[:start] + text[spans[1][0]:]
    return text[:spans[index - 1][1]] + text[end:]
