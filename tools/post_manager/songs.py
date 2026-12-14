"""Read Hugo music shortcodes in document order."""
import html
import json
import re
from urllib.parse import parse_qs, urlparse


def song_id(url: str) -> str | None:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
            "music.163.com", "y.music.163.com", "m.music.163.com"
        }:
            return None
        route = parsed if parsed.path in {"/song", "/m/song"} else urlparse(parsed.fragment)
        if route.path in {"/song", "/m/song"}:
            value = parse_qs(route.query).get("id", [""])[0]
            if re.fullmatch(r"[0-9]+", value):
                return value.lstrip("0") or None
    except ValueError:
        pass
    return None


# Consume a complete quoted argument before looking for code spans or delimiters.
_ATTR = re.compile(r'''([\w-]+)\s*=\s*("(?:\\.|[^"\\])*"|'[^']*'|\x60[^\x60]*\x60)''')
_TOKEN = re.compile(
    r"(?m)^ {0,3}(?P<fence>\x60{3,}|~{3,})[^\n]*|(?P<comment><!--)"
    r"|(?P<ticks>\x60+)|(?P<song>{{[<%]\s*song(?=\s))"
)


def _tokens(body):
    pos = 0
    while match := _TOKEN.search(body, pos):
        start, pos = match.span()
        if fence := match["fence"]:
            end = re.compile(r"(?m)^ {0,3}" + fence + fence[0] + r"*[ \t]*\r?$").search(body, pos)
            pos = end.end() if end else len(body)
        elif match["comment"]:
            end = body.find("-->", pos)
            pos = end + 3 if end >= 0 else len(body)
        elif ticks := match["ticks"]:
            end = re.compile(r"(?<!\x60)" + ticks + r"(?!\x60)").search(body, pos)
            if not end:
                continue
            pos = end.end()
        else:
            if body[body.rfind("\n", 0, start) + 1:start].startswith(("    ", "\t")):
                continue
            attrs = {}
            closing = ">}}" if match[0].startswith("{{<") else "%}}"
            while pos < len(body):
                if body[pos].isspace():
                    pos += 1
                elif body.startswith(closing, pos):
                    pos += len(closing)
                    yield start, pos, attrs
                    break
                elif attr := _ATTR.match(body, pos):
                    raw = attr[2]
                    try:
                        value = json.loads(raw) if raw.startswith('"') else raw[1:-1]
                        attrs[attr[1]] = html.unescape(value)
                    except json.JSONDecodeError:
                        pass
                    pos = attr.end()
                else:
                    break
            continue
        yield start, pos, None


def prose(body: str) -> str:
    parts, pos = [], 0
    for start, end, _ in _tokens(body):
        parts.append(body[pos:start])
        pos = end
    return " ".join(parts + [body[pos:]])


def parse_songs(body: str) -> list[dict]:
    result = []
    for _, _, attrs in _tokens(body):
        if not attrs:
            continue
        url = attrs.get("url", "")
        if identifier := song_id(url):
            track = {"id": identifier, "title": attrs.get("title", ""),
                     "artist": attrs.get("artist", ""), "url": url}
            if "note" in attrs:
                track["note"] = attrs["note"]
            result.append(track)
    return result
