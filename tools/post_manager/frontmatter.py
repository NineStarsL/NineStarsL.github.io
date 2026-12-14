"""Lossless TOML front matter parsing and targeted edits."""
import copy
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


@dataclass
class _Slot:
    path: tuple[str, ...]
    key_start: int
    start: int
    end: int


@dataclass
class _Post:
    id: str
    path: Path
    raw: bytes
    text: str
    front_start: int
    front_end: int
    data: dict
    info: dict


def _key_path(source: str) -> tuple[str, ...]:
    """Let TOML itself decode bare, quoted and dotted assignment keys."""
    value = tomllib.loads(source + " = 0")
    result = []
    while isinstance(value, dict) and len(value) == 1:
        key, value = next(iter(value.items()))
        result.append(key)
    if value != 0:
        raise ValueError("Cannot safely locate TOML key")
    return tuple(result)


def _value_end(text: str, start: int) -> int:
    """Find a value's lexical end, excluding its trailing comment/whitespace."""
    i, depth, last = start, 0, start
    quote = ""
    while i < len(text):
        c = text[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 2
                last = i
                continue
            if quote == '"""' and c == "\\":
                i += 2
                last = i
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = ""
            else:
                i += 1
            last = i
            continue
        if c in "\"'":
            quote = c * 3 if text.startswith(c * 3, i) else c
            i += len(quote)
            last = i
            continue
        if c == "#":
            if not depth:
                return last
            n = text.find("\n", i)
            i = len(text) if n < 0 else n + 1
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c in "\r\n" and not depth:
            return last
        if not c.isspace():
            last = i + 1
        i += 1
    return last


def _slots(front: str, tables: dict | None = None) -> tuple[dict[tuple[str, ...], _Slot], int]:
    """Locate assignments without serializing/reordering unrelated TOML."""
    found = {}
    section: tuple[str, ...] = ()
    first_table = len(front)
    i = 0
    while i < len(front):
        line_end = front.find("\n", i)
        line_end = len(front) if line_end < 0 else line_end + 1
        line = front[i:line_end]
        stripped = line.lstrip(" \t")
        if not stripped.strip() or stripped.startswith("#"):
            i = line_end
            continue
        if stripped.startswith("["):
            first_table = min(first_table, i)
            # Tables are single-line TOML syntax; quoted '#' is handled by TOML.
            header = stripped.rstrip("\r\n")
            marker = "]]" if header.startswith("[[") else "]"
            pos, quoted, escaped = len(marker), "", False
            end = -1
            while pos < len(header):
                char = header[pos]
                if quoted:
                    if escaped:
                        escaped = False
                    elif quoted == '"' and char == "\\":
                        escaped = True
                    elif char == quoted:
                        quoted = ""
                elif char in "\"'":
                    quoted = char
                elif header.startswith(marker, pos):
                    end = pos
                    break
                pos += 1
            if end < 0:
                raise ValueError("Cannot safely locate TOML table")
            name = header[len(marker):end]
            section = ("<array-table>",) if marker == "]]" else _key_path(name)
            if tables is not None:
                tables[section] = line_end
            i = line_end
            continue
        # Assignment '=' outside a quoted key.
        pos, quote, escaped = i, "", False
        while pos < line_end:
            c = front[pos]
            if quote:
                if escaped:
                    escaped = False
                elif quote == '"' and c == "\\":
                    escaped = True
                elif c == quote:
                    quote = ""
            elif c in "\"'":
                quote = c
            elif c == "=":
                break
            pos += 1
        if pos >= line_end:
            raise ValueError("Cannot safely locate TOML assignment")
        key_start = i + len(line) - len(stripped)
        key = front[key_start:pos].strip()
        start = pos + 1
        while start < len(front) and front[start] in " \t":
            start += 1
        end = _value_end(front, start)
        path = section + _key_path(key)
        found[path] = _Slot(path, key_start, start, end)
        n = front.find("\n", end)
        i = len(front) if n < 0 else n + 1
    return found, first_table


def _array_tokens(value: str) -> tuple[list[tuple[int, int, str]], list[int], int]:
    """Read a string array, retaining comment and whitespace positions."""
    if not value.startswith("[") or not value.endswith("]"):
        raise ValueError("Tags must use a TOML string array")
    tokens, commas = [], []
    i = 1
    while i < len(value) - 1:
        c = value[i]
        if c.isspace():
            i += 1
        elif c == "#":
            n = value.find("\n", i)
            i = len(value) - 1 if n < 0 else n + 1
        elif c == ",":
            commas.append(i)
            i += 1
        elif c in "\"'":
            if value.startswith(c * 3, i):
                raise ValueError("Multiline string tags cannot be safely edited")
            start, quote = i, c
            i += 1
            while i < len(value):
                if quote == '"' and value[i] == "\\":
                    i += 2
                elif value[i] == quote:
                    i += 1
                    break
                else:
                    i += 1
            decoded = tomllib.loads("x=" + value[start:i])["x"]
            tokens.append((start, i, decoded))
        else:
            raise ValueError("Tags contain syntax that cannot be safely edited")
    return tokens, commas, len(value) - 1


def _patch_tags(value: str, desired: list[str], newline: str) -> str:
    tokens, commas, close = _array_tokens(value)
    # Existing tags keep their spelling, escapes, whitespace and comments.
    kept = [i for i, token in enumerate(tokens) if token[2] in desired]
    existing = [tokens[i][2] for i in kept]
    additions = [tag for tag in desired if tag not in existing]
    keep_commas = set()
    for index in kept[:-1]:
        following = next((c for c in commas if c >= tokens[index][1]), None)
        if following is not None:
            keep_commas.add(following)
    edits = [(s, e, "") for i, (s, e, _) in enumerate(tokens) if i not in kept]
    edits += [(c, c + 1, "") for c in commas if c not in keep_commas]
    for start, end, replacement in sorted(edits, reverse=True):
        value = value[:start] + replacement + value[end:]
    if not additions:
        return value
    remaining, _, close = _array_tokens(value)
    if "\n" in value:
        if remaining:
            end = remaining[-1][1]
            value = value[:end] + "," + value[end:]
        close = len(value) - 1
        line_start = value.rfind("\n", 0, close) + 1
        closing_indent = value[line_start:close]
        if closing_indent.strip():
            # A final item and ']' may legitimately share their line.
            return value[:close] + " " + ", ".join(map(_quoted, additions)) + value[close:]
        indent = closing_indent + "  "
        if remaining:
            token_line = value.rfind("\n", 0, remaining[0][0]) + 1
            candidate = value[token_line:remaining[0][0]]
            if not candidate.strip():
                indent = candidate
        inserted = "".join(indent + _quoted(tag) + "," + newline for tag in additions)
        return value[:line_start] + inserted + value[line_start:]
    separator = ", " if remaining else ""
    return value[:close] + separator + ", ".join(map(_quoted, additions)) + value[close:]


def parse(raw: bytes, post_id: str):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Post is not UTF-8: " + post_id) from exc
    start = 1 if text.startswith("\ufeff") else 0
    opening = re.match(r"\+\+\+[ \t]*\r?\n", text[start:])
    if not opening:
        raise ValueError("Post requires +++ TOML front matter: " + post_id)
    front_start = start + opening.end()
    closing = re.search(r"(?m)^\+\+\+[ \t]*(?:\r?$)", text[front_start:])
    if not closing:
        raise ValueError("Unclosed TOML front matter: " + post_id)
    front_end = front_start + closing.start()
    try:
        data = tomllib.loads(text[front_start:front_end])
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML in {post_id}: {exc}") from exc
    return text, front_start, front_end, data, text[front_start + closing.end():]


def render(post: _Post, before: dict, after: dict) -> bytes:
    if before == after:
        return post.raw
    front = post.text[post.front_start:post.front_end]
    slots, insertion = _slots(front)
    newline = "\r\n" if "\r\n" in post.text[:post.front_end] else "\n"
    edits, added = [], []
    for key in ("draft", "pinned", "weight", "tags"):
        if before[key] == after[key]:
            continue
        paths = [(key,)]
        if key == "pinned":
            paths = [value for value in (("pinned",), ("params", "pinned")) if value in slots]
            existing_params = post.data.get("params", {})
            if "pinned" in existing_params and ("params", "pinned") not in slots:
                raise ValueError("Inline params.pinned cannot be safely edited: " + post.id)
            paths = paths or [("pinned",)]
        for field_path in paths:
            slot = slots.get(field_path)
            value = after[key]
            if value is None:
                if slot:
                    edits.append((slot.key_start, slot.end, ""))
                continue
            if key == "tags":
                replacement = _patch_tags(front[slot.start:slot.end], value, newline) if slot else "[" + ", ".join(map(_quoted, value)) + "]"
            elif isinstance(value, bool):
                replacement = "true" if value else "false"
            else:
                replacement = str(value)
            if slot:
                edits.append((slot.start, slot.end, replacement))
            else:
                if key in post.data:
                    raise ValueError("Cannot safely locate field: " + key)
                added.append(key + " = " + replacement + newline)
    if added:
        prefix = "" if insertion == 0 or front[insertion - 1] == "\n" else newline
        edits.append((insertion, insertion, prefix + "".join(added)))
    for start, end, replacement in sorted(edits, reverse=True):
        front = front[:start] + replacement + front[end:]
    result = post.text[:post.front_start] + front + post.text[post.front_end:]
    parsed = tomllib.loads(front)
    def unmanaged(data):
        other = copy.deepcopy(data)
        for field in ("draft", "pinned", "weight", "tags"):
            other.pop(field, None)
        if isinstance(other.get("params"), dict):
            other["params"].pop("pinned", None)
        return other
    if unmanaged(parsed) != unmanaged(post.data):
        raise ValueError("Cannot safely edit this TOML without changing unrelated fields")
    params = parsed.get("params", {})
    actual = {"draft": parsed.get("draft", False), "pinned": params.get("pinned", parsed.get("pinned", False)),
              "weight": parsed.get("weight"), "tags": parsed.get("tags", [])}
    if actual != after:
        raise ValueError("Cannot safely represent the requested front matter changes")
    return result.encode("utf-8")
