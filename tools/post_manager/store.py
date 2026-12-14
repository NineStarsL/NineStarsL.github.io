"""Local, conservative editing of Hugo TOML front matter (standard library only)."""
from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import threading
from urllib.parse import quote as urlquote
import uuid


if __package__:
    from . import frontmatter, health, site_config, songs
    from .file_ops import ConflictError, atomic_write, is_link
else:
    import frontmatter, health, site_config, songs
    from file_ops import ConflictError, atomic_write, is_link

_Post = frontmatter._Post


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


SITE_TZ = dt.timezone(dt.timedelta(hours=8))


def _publish_status(data):
    if data.get("draft"):
        return "draft"
    now = dt.datetime.now(SITE_TZ)
    for value, status in ((data.get("expiryDate"), "expired"),
                          (data.get("publishDate") or data.get("date"), "scheduled")):
        if not value:
            continue
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=SITE_TZ)
        if (status == "expired" and when <= now) or (status == "scheduled" and when > now):
            return status
    return "published"


class PostStore:
    """Edit draft/weight/tags and pinned without rewriting a Markdown document.

    Read params.pinned before root pinned. When editing, update every existing
    pinned spelling; if neither exists, insert root pinned (Hugo supports it).
    Unsupported complex representations are rejected rather than reformatted.
    """

    def __init__(self, project_root: str | Path, preview_prefix: str = "http://localhost:1313/posts/"):
        self.preview_prefix = preview_prefix.rstrip("/") + "/"
        self.root = Path(project_root).resolve()
        self.posts_root = self.root / "content" / "posts"
        self._check_root()
        if not self.posts_root.resolve().is_relative_to(self.root):
            raise ValueError("Posts directory escapes the project")
        self.batch_root = self.root / ".post-manager" / "batches"
        self._lock = threading.RLock()

    def _check_root(self):
        if is_link(self.posts_root.parent) or is_link(self.posts_root):
            raise ValueError("Posts directory must not contain links")

    def media_path(self, relative: str) -> Path:
        self._check_root()
        if (PurePosixPath(relative).suffix.lower() not in health.IMAGE_TYPES
                or health._actual(self.posts_root, relative) != relative):
            raise ValueError("Invalid image path")
        path = (self.posts_root / relative).resolve(strict=True)
        if not path.is_relative_to(self.posts_root) or not path.is_file():
            raise ValueError("Invalid image path")
        return path

    def create(self, payload: dict) -> dict:
        day = payload.get("date")
        if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            raise ValueError("Expected date YYYY-MM-DD")
        date = dt.date.fromisoformat(day)
        title = payload.get("title") or date.strftime("%m.%d")
        description = payload.get("description", "")
        draft = payload.get("draft", True)
        tags = payload.get("tags", ["生活"])
        location = payload.get("location", "")
        mood = payload.get("mood", "")
        weather = payload.get("weather", "")
        song_url = payload.get("songUrl", "")
        if (not isinstance(title, str) or not title.strip() or not isinstance(description, str)
                or not isinstance(draft, bool) or not isinstance(tags, list)
                or any(not isinstance(tag, str) or not tag.strip() for tag in tags)
                or any(not isinstance(v, str) for v in (location, mood, weather, song_url))):
            raise ValueError("随笔字段无效。")
        song_url = song_url.strip()
        if song_url and not songs.song_id(song_url):
            raise ValueError("songUrl must be a valid NetEase song link")
        timestamp = dt.datetime.combine(date, dt.datetime.now(SITE_TZ).time(), SITE_TZ)
        quote = frontmatter._quoted
        front_lines = [
            "+++",
            f"date = '{timestamp.isoformat(timespec='seconds')}'",
            f"draft = {str(draft).lower()}",
            f"title = {quote(title.strip())}",
            f"description = {quote(description)}",
            f"tags = [{', '.join(map(quote, tags))}]",
        ]
        for field_name, field_val in (("location", location), ("mood", mood), ("weather", weather)):
            if field_val.strip():
                front_lines.append(f"{field_name} = {quote(field_val.strip())}")
        front_lines.append("+++")
        body_parts = [""]
        if song_url:
            body_parts.append(f'{{{{< song url={quote(song_url)} >}}}}')
            body_parts.append("")
        body_parts.append("")
        raw = ("\n".join(front_lines) + "\n" + "\n".join(body_parts)).encode("utf-8")
        post_id = day + "/index.md"
        with self._lock:
            self._check_root()
            folder = self.posts_root / day
            flat = self.posts_root / (day + ".md")
            if is_link(folder) or folder.exists() or is_link(flat) or flat.exists():
                raise ConflictError("该日期已有随笔或同名目录，日期为 " + day)
            if self._ignored([post_id]):
                raise ValueError("随笔路径已被 Git 忽略。")
            try:
                folder.mkdir()
            except FileExistsError as exc:
                raise ConflictError("该日期已有随笔或同名目录，日期为 " + day) from exc
            path = folder / "index.md"
            try:
                self._atomic_write(path, raw, create=True)
            except Exception:
                try:
                    folder.rmdir()
                except OSError:
                    pass  # A competing creator may have populated it.
                raise
            return {"id": post_id, "post": self._read(post_id, path=path, inspect=True).info}

    def set_site_style(self, style: str) -> dict:
        with self._lock:
            return {"siteStyle": site_config.write_style(self.root, style)}

    def _ignored(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        paths = ["content/posts/" + value for value in ids]
        try:
            result = subprocess.run(
                ["git", "-C", str(self.root), "check-ignore", "--no-index", "-z", "--stdin"],
                input=("\0".join(paths) + "\0").encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
                check=False,
            )
            if result.returncode in (0, 1):
                ignored = set(result.stdout.decode("utf-8").rstrip("\0").split("\0"))
                return {value for value, full in zip(ids, paths) if full in ignored}
        except (OSError, subprocess.TimeoutExpired, UnicodeError):
            pass
        # Useful outside Git (e.g. copied projects); ordinary path rules only.
        ignored = set()
        try:
            rules = (self.root / ".gitignore").read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            rules = []
        for value, full in zip(ids, paths):
            matched = False
            for rule in rules:
                rule = rule.strip()
                if not rule or rule.startswith("#"):
                    continue
                negate = rule.startswith("!")
                rule = rule[1:] if negate else rule
                anchored = rule.startswith("/")
                rule = rule.lstrip("/")
                directory = rule.endswith("/")
                rule = rule.rstrip("/")
                candidates = [full] + [full[:i] for i, c in enumerate(full) if c == "/"]
                if anchored or "/" in rule:
                    hit = any(fnmatch.fnmatchcase(candidate, rule) for candidate in candidates)
                else:
                    hit = any(fnmatch.fnmatchcase(part, rule) for part in full.split("/"))
                if directory and full == rule:
                    hit = False
                if hit:
                    matched = not negate
            if matched:
                ignored.add(value)
        return ignored

    def _path(self, post_id: str, *, check_ignore: bool = True) -> Path:
        if not isinstance(post_id, str) or not post_id or "\\" in post_id:
            raise ValueError("Invalid post ID")
        relative = PurePosixPath(post_id)
        if relative.is_absolute() or relative.as_posix() != post_id or any(
            component in {".", ".."} or ":" in component for component in relative.parts
        ) or relative.suffix.lower() != ".md" or relative.name.lower() == "_index.md":
            raise ValueError("Invalid post ID: " + post_id)
        self._check_root()
        candidate = self.posts_root
        for component in relative.parts:
            candidate = candidate / component
            if is_link(candidate):
                raise ValueError("Symlink posts are not editable: " + post_id)
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("Post does not exist: " + post_id) from exc
        if not resolved.is_relative_to(self.posts_root) or not resolved.is_file():
            raise ValueError("Post path is outside the posts directory: " + post_id)
        if check_ignore and self._ignored([post_id]):
            raise ValueError("Ignored post is not editable: " + post_id)
        return resolved

    def _read(self, post_id: str, *, path: Path | None = None, inspect=False) -> _Post:
        path = path or self._path(post_id)
        raw = path.read_bytes()
        text, front_start, front_end, data, body = frontmatter.parse(raw, post_id)
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise ValueError("params must be a table: " + post_id)
        draft = data.get("draft", False)
        pinned = params.get("pinned", data.get("pinned", False))
        weight = data.get("weight")
        tags = data.get("tags", [])
        if not isinstance(draft, bool) or not isinstance(pinned, bool):
            raise ValueError("draft and pinned must be booleans: " + post_id)
        if weight is not None and (not isinstance(weight, int) or isinstance(weight, bool)):
            raise ValueError("weight must be an integer: " + post_id)
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise ValueError("tags must be a string array: " + post_id)
        date = data.get("date", "")
        if isinstance(date, (dt.date, dt.datetime)):
            date = date.isoformat()
        elif isinstance(date, str):
            if date:
                try:
                    dt.datetime.fromisoformat(date.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError("date must be an ISO date/time: " + post_id) from exc
        else:
            raise ValueError("date must be an ISO date/time: " + post_id)
        relative = PurePosixPath(post_id)
        url_path = relative.parent.as_posix() if relative.name == "index.md" else relative.with_suffix("").as_posix()
        url_path = "" if url_path == "." else url_path
        title = str(data.get("title", relative.parent.name if relative.name == "index.md" else relative.stem))
        tracks = songs.parse_songs(body)
        info = {"id": post_id, "title": title, "date": date, "draft": draft,
                "pinned": pinned, "weight": weight, "tags": list(tags), "revision": _hash(raw),
                "songs": tracks, "song": tracks[0] if tracks else None,
                "previewUrl": self.preview_prefix + (urlquote(url_path.strip("/"), safe="/") + "/" if url_path else "")}
        if inspect:
            info["publishStatus"] = _publish_status(data)
            info.update(health.inspect_post(self.root, post_id, data, body))
        return _Post(post_id, path, raw, text, front_start, front_end, data, info)

    @staticmethod
    def _date_number(value: str) -> int:
        try:
            date = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            offset = date.utcoffset() or dt.timedelta()
            return (date.toordinal() * 86_400_000_000 + date.hour * 3_600_000_000
                    + date.minute * 60_000_000 + date.second * 1_000_000 + date.microsecond
                    - int(offset.total_seconds() * 1_000_000))
        except (ValueError, TypeError):
            return 0

    @staticmethod
    def _summary(batch: dict) -> dict:
        return {key: batch[key] for key in ("id", "count", "createdAt")}

    def _batches(self) -> list[dict]:
        result = []
        if (self.batch_root.is_symlink() or self.batch_root.parent.is_symlink()
                or not self.batch_root.resolve().is_relative_to(self.root)):
            raise ValueError("Backup directory must not be a symlink")
        if self.batch_root.exists():
            for manifest in self.batch_root.glob("*/manifest.json"):
                try:
                    if manifest.is_symlink() or manifest.parent.is_symlink():
                        continue
                    batch = json.loads(manifest.read_text(encoding="utf-8"))
                    if (isinstance(batch, dict) and batch.get("status") == "applied"
                            and batch.get("id") == manifest.parent.name
                            and isinstance(batch.get("createdAt"), str)
                            and type(batch.get("count")) is int and batch["count"] > 0
                            and isinstance(batch.get("files"), list)
                            and len(batch["files"]) == batch["count"]
                            and all(isinstance(item, dict) and all(isinstance(item.get(key), str)
                                    for key in ("id", "backup", "beforeHash", "afterHash"))
                                    for item in batch["files"])):
                        result.append(batch)
                except (OSError, ValueError, KeyError):
                    continue
        return sorted(result, key=lambda item: (item["createdAt"], item["id"]), reverse=True)

    def list_posts(self) -> dict:
        with self._lock:
            self._check_root()
            ids = []
            if self.posts_root.exists():
                for current, directories, names in os.walk(self.posts_root, followlinks=False):
                    folder = Path(current)
                    directories[:] = [name for name in directories
                                      if not is_link(folder / name)]
                    ids.extend((folder / name).relative_to(self.posts_root).as_posix() for name in names
                               if name.lower().endswith(".md") and name.lower() != "_index.md")
            ignored = self._ignored(ids)
            posts, errors = [], []
            for post_id in ids:
                if post_id in ignored:
                    continue
                try:
                    posts.append(self._read(post_id, path=self._path(post_id, check_ignore=False), inspect=True).info)
                except (ValueError, OSError) as exc:
                    errors.append({"id": post_id, "error": str(exc)})
            posts.sort(key=lambda post: (not post["pinned"],
                       post["weight"] if post["weight"] not in (None, 0) else float("inf"),
                       -self._date_number(post["date"]), post["title"], post["id"]))
            batches = self._batches()
            return {"health": health.summary(posts), "siteStyle": site_config.read_style(self.root),
                    "posts": posts, "tags": sorted({tag for post in posts for tag in post["tags"]}),
                    "lastBatch": self._summary(batches[0]) if batches else None, "errors": errors}

    @staticmethod
    def _state(post: _Post) -> dict:
        return {key: post.info[key] for key in ("draft", "pinned", "weight", "tags")}

    def _prepare(self, payload: dict) -> list[tuple[_Post, dict, bytes]]:
        if not isinstance(payload, dict):
            raise ValueError("Expected an object")
        ids, revisions, changes = (payload.get(key) for key in ("ids", "revisions", "changes"))
        if not isinstance(ids, list) or not ids or any(not isinstance(value, str) for value in ids):
            raise ValueError("Select at least one post")
        if len(set(os.path.normcase(value) for value in ids)) != len(ids):
            raise ValueError("Duplicate post IDs")
        if not isinstance(revisions, dict):
            raise ValueError("Revisions are required")
        allowed = {"draft", "pinned", "weight", "add_tags", "remove_tags"}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise ValueError("Unknown or empty changes")
        for key in ("draft", "pinned"):
            if key in changes and not isinstance(changes[key], bool):
                raise ValueError(key + " must be a boolean")
        if "weight" in changes and changes["weight"] is not None:
            value = changes["weight"]
            if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
                raise ValueError("weight must be a positive integer or null")
        normalized = dict(changes)
        for key in ("add_tags", "remove_tags"):
            value = changes.get(key, [])
            if not isinstance(value, list) or any(not isinstance(tag, str) or not tag.strip() for tag in value):
                raise ValueError(key + " must be a list of nonempty strings")
            normalized[key] = list(dict.fromkeys(tag.strip() for tag in value))
        if set(normalized["add_tags"]) & set(normalized["remove_tags"]):
            raise ValueError("A tag cannot be both added and removed")
        prepared = []
        for post_id in ids:
            post = self._read(post_id)
            if revisions.get(post_id) != post.info["revision"]:
                raise ConflictError("Post changed; refresh before editing: " + post_id)
            after = self._state(post)
            after["tags"] = list(after["tags"])
            for key in ("draft", "pinned", "weight"):
                if key in normalized:
                    after[key] = normalized[key]
            after["tags"] = [tag for tag in after["tags"] if tag not in normalized["remove_tags"]]
            after["tags"].extend(tag for tag in normalized["add_tags"] if tag not in after["tags"])
            prepared.append((post, after, frontmatter.render(post, self._state(post), after)))
        return prepared

    def preview(self, payload: dict) -> dict:
        with self._lock:
            prepared = self._prepare(payload)
            rows = [{"id": post.id, "title": post.info["title"], "before": self._state(post), "after": after}
                    for post, after, raw in prepared if raw != post.raw]
            return {"count": len(rows), "changes": rows}

    _atomic_write = staticmethod(atomic_write)

    def _save_manifest(self, batch: dict) -> None:
        self._atomic_write(self.batch_root / batch["id"] / "manifest.json",
                           (json.dumps(batch, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def _replace_many(self, records: list[tuple[Path, bytes, bytes]]) -> None:
        written = []
        try:
            for path, before, after in records:
                self._path(path.relative_to(self.posts_root).as_posix())
                if path.read_bytes() != before:
                    raise ConflictError("Post changed during the operation: " + str(path))
                self._atomic_write(path, after, expected=before)
                written.append((path, before, after))
        except Exception as exc:
            failures = []
            for path, before, after in reversed(written):
                try:
                    if path.read_bytes() != after:
                        raise ConflictError("File changed during rollback")
                    self._atomic_write(path, before, expected=after)
                except Exception as rollback_error:
                    failures.append(str(path) + ": " + str(rollback_error))
            if failures:
                raise ConflictError("Rollback needs attention: " + "; ".join(failures)) from exc
            raise

    def apply(self, payload: dict) -> dict:
        with self._lock:
            prepared = [(post, after, raw) for post, after, raw in self._prepare(payload) if raw != post.raw]
            if not prepared:
                return {"updated": 0, "batch": None}
            self._batches()  # Also reject symlink backup directories before writing.
            now = dt.datetime.now(dt.timezone.utc)
            batch_id = now.strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:8]
            folder = self.batch_root / batch_id
            folder.mkdir(parents=True, exist_ok=False)
            batch = {"id": batch_id, "count": len(prepared), "createdAt": now.isoformat(),
                     "status": "pending", "files": []}
            for index, (post, _, raw) in enumerate(prepared):
                backup = f"{index:04d}.bin"
                self._atomic_write(folder / backup, post.raw)
                batch["files"].append({"id": post.id, "backup": backup,
                                       "beforeHash": _hash(post.raw), "afterHash": _hash(raw)})
            self._save_manifest(batch)
            try:
                self._replace_many([(post.path, post.raw, raw) for post, _, raw in prepared])
                batch["status"] = "applied"
                self._save_manifest(batch)
            except Exception:
                # A final manifest-write failure must also undo successful file writes.
                if batch["status"] == "applied":
                    self._replace_many([(post.path, raw, post.raw) for post, _, raw in prepared])
                batch["status"] = "failed"
                self._save_manifest(batch)
                raise
            return {"updated": len(prepared), "batch": self._summary(batch)}

    def undo(self, batch_id: str) -> dict:
        with self._lock:
            batches = self._batches()
            if not batches or batches[0]["id"] != batch_id:
                raise ValueError("Only the latest active batch can be undone")
            batch = batches[0]
            records = []
            for item in batch["files"]:
                path = self._path(item["id"])
                current = path.read_bytes()
                if _hash(current) != item["afterHash"]:
                    raise ConflictError("Post changed after the batch; undo refused: " + item["id"])
                backup_name = item["backup"]
                if not re.fullmatch(r"[0-9]{4,}\.bin", backup_name):
                    raise ValueError("Invalid backup path")
                backup = self.batch_root / batch_id / backup_name
                if backup.is_symlink():
                    raise ValueError("Backup must not be a symlink")
                original = backup.read_bytes()
                if _hash(original) != item["beforeHash"]:
                    raise ValueError("Backup integrity check failed")
                records.append((path, current, original))
            self._replace_many(records)
            batch["status"] = "undone"
            try:
                self._save_manifest(batch)
            except Exception:
                self._replace_many([(path, original, current) for path, current, original in records])
                raise
            return {"restored": len(records), "batch_id": batch_id}
