"""Read-only checks for Hugo page bundles and local image references."""
from collections import defaultdict
import hashlib
from html import unescape
from html.parser import HTMLParser
import os
from pathlib import Path, PurePosixPath
import re
from urllib.parse import quote, unquote

if __package__:
    from .file_ops import is_link
    from .songs import prose
else:
    from file_ops import is_link
    from songs import prose

IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
               ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif",
               ".bmp": "image/bmp", ".ico": "image/x-icon"}
COUNTS = {"brokenImage": "brokenImages",
          "caseMismatch": "caseMismatches", "duplicateImage": "duplicateImages",
          "missingCover": "missingCovers", "missingDescription": "missingDescriptions"}


class _Images(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.urls.append(dict(attrs).get("src") or "")


_INLINE = re.compile(r'!\[(?:\\.|[^\]\\])*\]\(\s*(?:<([^>]+)>|((?:\\.|[^()\s\\]|\([^()]*\))+))'
                     r'''(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)''')


def _references(text):
    parser = _Images()
    parser.feed(text)
    yield from parser.urls
    for match in _INLINE.finditer(text):
        yield unescape(re.sub(r"\\([() ])", r"\1", match[1] or match[2]))
    definitions = {k.casefold(): v.strip("<>") for k, v in
                   re.findall(r"(?m)^ {0,3}\[([^\]]+)\]:\s*(<[^>]+>|\S+)", text)}
    for alt, label in re.findall(r"!\[([^\]]*)\](?:\[([^\]]*)\])?(?!\()", text):
        key = (label or alt).casefold()
        if key in definitions:
            yield definitions[key]


def _local(url):
    if re.match(r"^(?:[a-zA-Z][\w+.-]*:|//)", url):
        return None
    return unquote(re.split(r"[?#]", url, 1)[0]).removeprefix("./")


def _actual(root, relative):
    """Compare directory entries even on case-insensitive filesystems."""
    path = root
    if is_link(root) or "\\" in relative or "\0" in relative:
        return None
    for part in relative.split("/"):
        if part in ("", ".", "..") or ":" in part or not path.is_dir():
            return None
        names = [entry.name for entry in path.iterdir() if entry.name.casefold() == part.casefold()]
        if not names:
            return None
        path /= part if part in names else sorted(names)[0]
        if is_link(path):
            return None
    return path.relative_to(root).as_posix() if path.is_file() else None


def _inventory(folder, recursive):
    sizes = defaultdict(list)
    for current, dirs, files in os.walk(folder, followlinks=False):
        base = Path(current)
        dirs[:] = sorted(d for d in dirs if recursive and not is_link(base / d)
                          and not (base / d / "index.md").exists())
        for name in sorted(files):
            path = base / name
            if path.suffix.lower() not in IMAGE_TYPES or is_link(path) or not path.is_file():
                continue
            size = path.stat().st_size
            sizes[size].append(path)
    # Distinct sizes cannot be duplicates. Only hash candidates with peers.
    for group in sizes.values():
        if len(group) < 2:
            continue
        seen = {}
        for path in group:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            name = path.relative_to(folder).as_posix()
            if digest in seen:
                yield {"type": "duplicateImage", "path": name, "duplicateOf": seen[digest]}
            else:
                seen[digest] = name


def inspect_post(root: Path, post_id: str, data: dict, body: str) -> dict:
    posts = root / "content" / "posts"
    relative = PurePosixPath(post_id)
    folder = posts / relative.parent
    params = data.get("params", {})
    cover = data.get("cover", params.get("cover", ""))
    if isinstance(cover, dict):
        cover = cover.get("image")
    cover = cover.strip() if isinstance(cover, str) else ""
    text = prose(body)
    issues = []
    thumb = None
    if not str(data.get("description", "")).strip():
        issues.append({"type": "missingDescription"})
    if not cover:
        issues.append({"type": "missingCover"})
    checked = set()
    for url in [cover, *_references(text)]:
        name = _local(url.strip())
        if name is None or name in checked or not url:
            continue
        checked.add(name)
        base, target = folder, name
        if name.startswith("/posts/"):
            base, target = posts, name[7:]
        elif name.startswith("/"):
            base, target = root / "static", name[1:]
        actual = _actual(base, target)
        if actual is None:
            issues.append({"type": "missingCover" if url == cover else "brokenImage", "path": name})
            continue
        if actual != target:
            issues.append({"type": "caseMismatch", "path": name, "actual": actual})
        if url == cover and base != root / "static" and Path(actual).suffix.lower() in IMAGE_TYPES:
            thumb = "/api/media/" + quote((base / actual).relative_to(posts).as_posix())
    issues.extend(_inventory(folder, relative.name.lower() == "index.md"))
    plain = re.sub(r"<[^>]*>|{{[<%].*?[>%]}}", " ", _INLINE.sub(" ", text), flags=re.S)
    words = re.findall(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", plain)
    return {"coverImage": _local(cover) or None, "coverThumbUrl": thumb,
            "healthIssues": issues, "wordCount": len(words)}


def summary(posts):
    items = [{"postId": post["id"], **issue} for post in posts for issue in post["healthIssues"]]
    counts = dict.fromkeys(COUNTS.values(), 0)
    for item in items:
        counts[COUNTS[item["type"]]] += 1
    return {"totalIssues": len(items), **counts, "items": items}
