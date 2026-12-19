"""Minimal JSONC (JSON with comments and trailing commas) reader and patcher.

The patcher edits the original text in place so comments, formatting, line
endings and unrelated settings are preserved. It is intentionally small: it
does not serialize the whole document back from a Python object.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_HEX = frozenset("0123456789abcdefABCDEF")
_WHITESPACE = " \t\r\n"


class JsoncError(ValueError):
    """Invalid JSONC document or unsupported patch request."""

    def __init__(self, message: str, text: str | None = None, pos: int | None = None) -> None:
        if text is not None and pos is not None:
            line = text.count("\n", 0, pos) + 1
            column = pos - (text.rfind("\n", 0, pos) + 1) + 1
            message = f"{message} (line {line}, column {column})"
        super().__init__(message)


@dataclass
class JsonNode:
    start: int
    end: int


@dataclass
class JsonScalar(JsonNode):
    pass


@dataclass
class JsonArray(JsonNode):
    items: list[JsonNode] = field(default_factory=list)


@dataclass
class JsonProperty:
    key: str
    key_start: int
    key_end: int
    value: JsonNode
    comma: int | None = None


@dataclass
class JsonObject(JsonNode):
    entries: list[JsonProperty] = field(default_factory=list)


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.length = len(text)
        self.pos = 0

    def error(self, message: str, pos: int | None = None) -> JsoncError:
        return JsoncError(message, self.text, self.pos if pos is None else pos)

    def skip(self) -> None:
        text = self.text
        while self.pos < self.length:
            char = text[self.pos]
            if char in _WHITESPACE:
                self.pos += 1
            elif text.startswith("//", self.pos):
                newline = text.find("\n", self.pos + 2)
                self.pos = self.length if newline == -1 else newline + 1
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end == -1:
                    raise self.error("unterminated block comment")
                self.pos = end + 2
            else:
                return

    def parse(self) -> JsonNode:
        self.skip()
        if self.pos >= self.length:
            raise self.error("empty document")
        node = self.parse_value()
        self.skip()
        if self.pos != self.length:
            raise self.error("unexpected trailing content")
        return node

    def parse_value(self) -> JsonNode:
        self.skip()
        if self.pos >= self.length:
            raise self.error("unexpected end of document")
        char = self.text[self.pos]
        if char == "{":
            return self.parse_object()
        if char == "[":
            return self.parse_array()
        if char == '"':
            start = self.pos
            _decoded, end = self.parse_string()
            return JsonScalar(start, end)
        for literal in ("true", "false", "null"):
            if self.text.startswith(literal, self.pos):
                start = self.pos
                self.pos += len(literal)
                return JsonScalar(start, self.pos)
        match = _NUMBER.match(self.text, self.pos)
        if match:
            start = self.pos
            self.pos = match.end()
            return JsonScalar(start, self.pos)
        raise self.error(f"unexpected character {char!r}")

    def parse_string(self) -> tuple[str, int]:
        """Parse a string token and return (decoded value, end position)."""
        start = self.pos
        if self.text[self.pos] != '"':
            raise self.error("expected string")
        self.pos += 1
        while self.pos < self.length:
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                raw = self.text[start : self.pos]
                try:
                    decoded = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise self.error(f"invalid string: {exc.msg}", start) from exc
                return decoded, self.pos
            if char == "\\":
                self.pos += 1
                if self.pos >= self.length:
                    raise self.error("unterminated escape sequence")
                escape = self.text[self.pos]
                if escape == "u":
                    digits = self.text[self.pos + 1 : self.pos + 5]
                    if len(digits) != 4 or any(item not in _HEX for item in digits):
                        raise self.error("invalid unicode escape")
                    self.pos += 5
                elif escape in '"\\/bfnrt':
                    self.pos += 1
                else:
                    raise self.error(f"invalid escape sequence \\{escape}")
            elif ord(char) < 0x20:
                raise self.error("unescaped control character in string")
            else:
                self.pos += 1
        raise self.error("unterminated string", start)

    def parse_object(self) -> JsonObject:
        start = self.pos
        self.pos += 1
        entries: list[JsonProperty] = []
        self.skip()
        if self.pos < self.length and self.text[self.pos] == "}":
            self.pos += 1
            return JsonObject(start, self.pos, entries)
        while True:
            self.skip()
            if self.pos >= self.length:
                raise self.error("unterminated object", start)
            if self.text[self.pos] != '"':
                raise self.error("expected a double-quoted property name")
            key_start = self.pos
            key, key_end = self.parse_string()
            self.skip()
            if self.pos >= self.length or self.text[self.pos] != ":":
                raise self.error("expected ':' after property name")
            self.pos += 1
            value = self.parse_value()
            entry = JsonProperty(key, key_start, key_end, value)
            entries.append(entry)
            self.skip()
            if self.pos >= self.length:
                raise self.error("unterminated object", start)
            char = self.text[self.pos]
            if char == ",":
                entry.comma = self.pos
                self.pos += 1
                self.skip()
                if self.pos < self.length and self.text[self.pos] == "}":
                    self.pos += 1
                    return JsonObject(start, self.pos, entries)
                continue
            if char == "}":
                self.pos += 1
                return JsonObject(start, self.pos, entries)
            raise self.error("expected ',' or '}' in object")

    def parse_array(self) -> JsonArray:
        start = self.pos
        self.pos += 1
        items: list[JsonNode] = []
        self.skip()
        if self.pos < self.length and self.text[self.pos] == "]":
            self.pos += 1
            return JsonArray(start, self.pos, items)
        while True:
            items.append(self.parse_value())
            self.skip()
            if self.pos >= self.length:
                raise self.error("unterminated array", start)
            char = self.text[self.pos]
            if char == ",":
                self.pos += 1
                self.skip()
                if self.pos < self.length and self.text[self.pos] == "]":
                    self.pos += 1
                    return JsonArray(start, self.pos, items)
                continue
            if char == "]":
                self.pos += 1
                return JsonArray(start, self.pos, items)
            raise self.error("expected ',' or ']' in array")


def parse_jsonc(text: str) -> JsonNode:
    """Parse a JSONC document and return its root node."""
    return _Parser(text).parse()


def loads_jsonc(text: str) -> Any:
    """Decode a JSONC document to Python values (for validation and tests)."""
    return to_python(parse_jsonc(text), text)


def to_python(node: JsonNode, text: str) -> Any:
    """Convert a node from :func:`parse_jsonc` back to Python values."""
    if isinstance(node, JsonObject):
        return {entry.key: to_python(entry.value, text) for entry in node.entries}
    if isinstance(node, JsonArray):
        return [to_python(item, text) for item in node.items]
    return json.loads(text[node.start : node.end])


def find_node(text: str, path: Sequence[str]) -> JsonNode | None:
    """Return the value node at ``path`` (last duplicate key wins), or None."""
    node = parse_jsonc(text)
    for key in path:
        if not isinstance(node, JsonObject):
            return None
        entry = _find_entry(node, key)
        if entry is None:
            return None
        node = entry.value
    return node


def get_value(text: str, path: Sequence[str]) -> Any:
    """Return the Python value at ``path``, or None when absent."""
    node = find_node(text, path)
    if node is None:
        return None
    return to_python(node, text)


def _find_entry(obj: JsonObject, key: str) -> JsonProperty | None:
    for entry in reversed(obj.entries):
        if entry.key == key:
            return entry
    return None


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _indent_unit(text: str) -> str:
    """Best-effort indentation unit used by the document (default two spaces)."""
    spaces: list[int] = []
    for line in text.splitlines():
        prefix = line[: len(line) - len(line.lstrip(" \t"))]
        if not prefix:
            continue
        if "\t" in prefix:
            return "\t"
        spaces.append(len(prefix))
    if not spaces:
        return "  "
    positive = [size for size in spaces if size > 0]
    if not positive:
        return "  "
    smallest = min(positive)
    return " " * (smallest if smallest <= 8 else 2)


def _line_indent(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    end = line_start
    while end < len(text) and text[end] in " \t":
        end += 1
    return text[line_start:end]


def _render(value: Any, indent: str, newline: str, unit: str = "  ") -> str:
    rendered = json.dumps(value, ensure_ascii=False, indent=1)
    lines = rendered.split("\n")
    output = [lines[0]]
    for line in lines[1:]:
        stripped = line.lstrip(" ")
        depth = len(line) - len(stripped)
        output.append(newline + indent + unit * depth + stripped)
    return "".join(output)


def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    # Edits are listed in output order; apply them from the end. The index
    # tie-breaker makes two insertions at the same offset keep that order
    # (the later insertion is applied first, then the earlier one lands before it).
    ordered = sorted(
        enumerate(edits), key=lambda item: (item[1][0], item[1][1], item[0]), reverse=True
    )
    result = text
    previous_start = len(text) + 1
    for _index, (start, end, replacement) in ordered:
        if end > previous_start:
            raise JsoncError("internal error: overlapping JSONC edits")
        result = result[:start] + replacement + result[end:]
        previous_start = start
    return result


def _nest(keys: Sequence[str], value: Any) -> Any:
    nested = value
    for key in reversed(keys):
        nested = {key: nested}
    return nested


def _insert_property(text: str, obj: JsonObject, key: str, value: Any) -> str:
    newline = _newline(text)
    closing = obj.end - 1
    if closing <= obj.start or text[closing] != "}":
        raise JsoncError("internal error: object span does not end with '}'")
    base_indent = _line_indent(text, obj.start)
    unit = _indent_unit(text)
    entries = obj.entries
    if entries:
        first = entries[0]
        first_line_start = text.rfind("\n", 0, first.key_start) + 1
        before_key = text[first_line_start : first.key_start]
        entry_indent = before_key if before_key.strip() == "" else base_indent + unit
    else:
        entry_indent = base_indent + unit
    rendered = _render(value, entry_indent, newline, unit)
    key_json = json.dumps(key, ensure_ascii=False)
    property_text = f"{entry_indent}{key_json}: {rendered}"

    if not entries:
        inner = text[obj.start + 1 : closing]
        if inner.strip() == "":
            replacement = newline + property_text + newline + base_indent
            return text[: obj.start + 1] + replacement + text[closing:]
        # Keep comments already inside the empty object, inserting before them.
        insertion = property_text + newline + entry_indent
        pos = obj.start + 1
        return text[:pos] + newline + insertion + text[pos:]

    last = entries[-1]
    if last.comma is not None:
        anchor = last.comma + 1
        edits: list[tuple[int, int, str]] = []
    else:
        anchor = last.value.end
        edits = [(anchor, anchor, ",")]
    # Keep an inline comment attached to the previous line: insert the new
    # property after that line's newline, before the closing brace.
    line_end = text.find("\n", anchor, closing)
    if line_end != -1:
        insert_at = line_end + 1
        insertion = f"{property_text}{newline}"
    else:
        insert_at = closing
        insertion = newline + property_text + newline + base_indent
    edits.append((insert_at, insert_at, insertion))
    return _apply_edits(text, edits)


def _replace_value(text: str, node: JsonNode, value: Any) -> str:
    indent = _line_indent(text, node.start)
    rendered = _render(value, indent, _newline(text), _indent_unit(text))
    return text[: node.start] + rendered + text[node.end :]


def _set_recursive(text: str, node: JsonNode, path: Sequence[str], value: Any) -> str:
    if not isinstance(node, JsonObject):
        raise JsoncError(f"cannot set {'.'.join(path)!r}: parent value is not an object")
    key = path[0]
    entry = _find_entry(node, key)
    if len(path) == 1:
        if entry is not None:
            return _replace_value(text, entry.value, value)
        return _insert_property(text, node, key, value)
    if entry is not None:
        return _set_recursive(text, entry.value, path[1:], value)
    return _insert_property(text, node, key, _nest(path[1:], value))


def patch_set(text: str, path: Sequence[str], value: Any) -> str:
    """Set ``path`` to ``value`` in a JSONC document, preserving formatting."""
    if not path:
        raise JsoncError("path must not be empty")
    root = parse_jsonc(text)
    if not isinstance(root, JsonObject):
        raise JsoncError("the document root must be an object to patch a property")
    result = _set_recursive(text, root, path, value)
    parse_jsonc(result)
    return result


def _remove_entry(text: str, obj: JsonObject, index: int) -> str:
    newline = _newline(text)
    entry = obj.entries[index]
    line_start = text.rfind("\n", 0, entry.key_start) + 1
    own_line = text[line_start : entry.key_start].strip() == ""
    start = line_start if own_line else entry.key_start
    edits: list[tuple[int, int, str]] = []

    if entry.comma is not None:
        end = entry.comma + 1
    else:
        end = entry.value.end
        if index > 0:
            previous = obj.entries[index - 1]
            if previous.comma is None:
                raise JsoncError("internal error: previous property has no comma")
            edits.append((previous.comma, previous.comma + 1, ""))

    if own_line:
        # Consume trailing spaces and the newline when the rest of the line is
        # empty; leave inline comments intact.
        cursor = end
        while cursor < len(text) and text[cursor] in " \t":
            cursor += 1
        if text.startswith(newline, cursor):
            end = cursor + len(newline)
        elif text.startswith("\n", cursor):
            end = cursor + 1
        elif text.startswith("\r", cursor) and text.startswith("\r\n", cursor):
            end = cursor + 2
    else:
        while end < len(text) and text[end] in " \t":
            end += 1
    edits.append((start, end, ""))
    return _apply_edits(text, edits)


def patch_unset(text: str, path: Sequence[str]) -> tuple[str, bool]:
    """Remove ``path`` from a JSONC document.

    Returns ``(new_text, changed)``. Comments around the removed property are
    kept, except that a removed property's own line disappears.
    """
    if not path:
        raise JsoncError("path must not be empty")
    result = text
    changed = False
    # Duplicate keys are legal JSONC and the last one wins when reading, so
    # remove every matching property to make the path truly absent.
    while True:
        root = parse_jsonc(result)
        if not isinstance(root, JsonObject):
            return result, changed
        node: JsonNode = root
        for key in path[:-1]:
            if not isinstance(node, JsonObject):
                return result, changed
            entry = _find_entry(node, key)
            if entry is None:
                return result, changed
            node = entry.value
        if not isinstance(node, JsonObject):
            return result, changed
        matches = [i for i, entry in enumerate(node.entries) if entry.key == path[-1]]
        if not matches:
            return result, changed
        result = _remove_entry(result, node, matches[-1])
        parse_jsonc(result)
        changed = True
