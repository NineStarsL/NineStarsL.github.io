"""Edit only the defaultStyle value in hugo.toml."""
from pathlib import Path
import tomllib

if __package__:
    from .file_ops import atomic_write, is_link
    from .frontmatter import _slots
else:
    from file_ops import atomic_write, is_link
    from frontmatter import _slots

STYLES = ("journal", "glass", "zine")


def _load(root):
    path = Path(root) / "hugo.toml"
    if is_link(path):
        raise ValueError("Unsafe hugo.toml path")
    raw = path.read_bytes() if path.exists() else None
    text = (raw or b"").decode("utf-8-sig")
    data = tomllib.loads(text)
    if not isinstance(data.get("params", {}), dict):
        raise ValueError("Hugo params must be a table")
    return path, raw, text, data


def read_style(root) -> str:
    data = _load(root)[3]
    return data.get("params", {}).get("defaultStyle", data.get("defaultStyle", "journal"))


def write_style(root, style: str) -> str:
    if style not in STYLES:
        raise ValueError("Expected journal, glass or zine")
    path, raw, text, data = _load(root)
    tables = {}
    slots, first = _slots(text, tables)
    key = ("params", "defaultStyle")
    if key not in slots and "defaultStyle" in data and "defaultStyle" not in data.get("params", {}):
        key = ("defaultStyle",)
    if slot := slots.get(key):
        quote = "'" if text[slot.start] == "'" else '"'
        updated = text[:slot.start] + quote + style + quote + text[slot.end:]
    else:
        newline = "\r\n" if "\r\n" in text else "\n"
        offset = tables.get(("params",), first)
        field = "defaultStyle" if ("params",) in tables else "params.defaultStyle"
        prefix = newline if offset and text[offset-1] != "\n" else ""
        updated = text[:offset] + prefix + f"{field} = '{style}'" + newline + text[offset:]
    target = data if len(key) == 1 else data.setdefault("params", {})
    target["defaultStyle"] = style
    if tomllib.loads(updated) != data:
        raise ValueError("Cannot safely update Hugo style")
    encoded = updated.encode("utf-8-sig" if raw and raw.startswith(b"\xef\xbb\xbf") else "utf-8")
    if encoded != raw:
        atomic_write(path, encoded, expected=raw, create=raw is None)
    return style
