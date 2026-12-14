"""Run with python -m unittest discover -s tools/post_manager -p test_store.py."""
from pathlib import Path
import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch

try:
    from . import site_config
    from .store import ConflictError, PostStore
except ImportError:
    import site_config
    from store import ConflictError, PostStore


class PostStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.posts = self.root / "content" / "posts"
        self.posts.mkdir(parents=True)
        self.store = PostStore(self.root)

    def write(self, name="day/index.md", front=None, body="正文\n", bom=False, crlf=False):
        if front is None:
            front = 'title = "测试"\ndate = "2026-11-03T10:00:00+08:00"\ndraft = false\ntags = ["生活"]\n'
        text = "+++\n" + front + "+++\n" + body
        if crlf:
            text = text.replace("\n", "\r\n")
        raw = ("\ufeff" if bom else "").encode("utf-8") + text.encode("utf-8")
        path = self.posts / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path, raw

    def payload(self, ids=None, **changes):
        posts = self.store.list_posts()["posts"]
        ids = ids or [post["id"] for post in posts]
        revisions = {post["id"]: post["revision"] for post in posts}
        return {"ids": ids, "revisions": revisions, "changes": changes}

    def test_preserves_bom_crlf_comments_cover_and_body_then_undo(self):
        front = ('# 开头注释\ntitle = "标题"\ndraft = false # 保留注释\n'
                 'tags = [\n  "生活", # 标签注释\n  "旧标签",\n]\n'
                 '[cover]\nimage = "cover.jpg" # 封面注释\nrelative = true\n')
        body = '---\n正文 {{< song url="https://music.163.com/#/song?id=123" >}}\n'
        path, original = self.write(front=front, body=body, bom=True, crlf=True)
        payload = self.payload(draft=True, pinned=True, weight=2, add_tags=["新标签"], remove_tags=["旧标签"])
        preview = self.store.preview(payload)
        self.assertEqual(preview["count"], 1)
        self.assertEqual(path.read_bytes(), original)
        result = self.store.apply(payload)
        current = path.read_bytes()
        self.assertTrue(current.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", current.replace(b"\r\n", b""))
        self.assertTrue(current.endswith(body.replace("\n", "\r\n").encode()))
        self.assertIn('# 标签注释'.encode(), current)
        self.assertIn('[cover]\r\nimage = "cover.jpg" # 封面注释\r\nrelative = true'.encode(), current)
        info = self.store.list_posts()["posts"][0]
        self.assertEqual((info["draft"], info["pinned"], info["weight"], info["tags"]),
                         (True, True, 2, ["生活", "新标签"]))
        self.assertEqual(info["song"]["id"], "123")
        self.assertEqual(self.store.list_posts()["lastBatch"]["id"], result["batch"]["id"])
        self.store.undo(result["batch"]["id"])
        self.assertEqual(path.read_bytes(), original)
        self.assertIsNone(self.store.list_posts()["lastBatch"])

    def test_params_and_root_pinned_are_synchronized(self):
        self.write(front='pinned = false\n[params]\npinned = false # keep\n[cover]\nimage="a.jpg"\n')
        self.store.apply(self.payload(pinned=True))
        raw = (self.posts / "day/index.md").read_text(encoding="utf-8")
        self.assertEqual(raw.count("pinned = true"), 2)
        self.assertIn("# keep", raw)

    def test_clear_weight_retains_its_comment(self):
        path, _ = self.write(front='title="T"\nweight = 3 # a useful note\n[cover]\nimage="x"\n')
        self.store.apply(self.payload(weight=None))
        self.assertIn("# a useful note", path.read_text())
        self.assertIsNone(self.store.list_posts()["posts"][0]["weight"])

    def test_conflict_validates_entire_batch_before_writing(self):
        first, original = self.write("a/index.md")
        second, _ = self.write("b/index.md")
        payload = self.payload(draft=True)
        second.write_bytes(second.read_bytes() + b"changed")
        with self.assertRaises(ConflictError):
            self.store.apply(payload)
        self.assertEqual(first.read_bytes(), original)
        self.assertFalse((self.root / ".post-manager").exists())

    def test_undo_does_not_overwrite_typora_changes(self):
        path, _ = self.write()
        result = self.store.apply(self.payload(draft=True))
        changed = path.read_bytes() + b"later edit"
        path.write_bytes(changed)
        with self.assertRaises(ConflictError):
            self.store.undo(result["batch"]["id"])
        self.assertEqual(path.read_bytes(), changed)

    def test_batch_write_failure_rolls_back(self):
        first, original = self.write("a/index.md")
        second, second_original = self.write("b/index.md")
        atomic = self.store._atomic_write
        failed = False

        def fail_once(path, raw, *, expected=None):
            nonlocal failed
            if path == second and not failed:
                failed = True
                raise OSError("simulated disk failure")
            atomic(path, raw, expected=expected)

        with patch.object(self.store, "_atomic_write", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.store.apply(self.payload(draft=True))
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(second.read_bytes(), second_original)
        self.assertIsNone(self.store.list_posts()["lastBatch"])

    def test_bad_paths_ignored_posts_and_invalid_toml(self):
        self.write()
        self.write("item-record/index.md")
        self.write("_index.md")
        self.write("broken.md", front='title="unfinished\n')
        (self.root / ".gitignore").write_text("/content/posts/item-record/\n", encoding="utf-8")
        listed = self.store.list_posts()
        self.assertEqual([post["id"] for post in listed["posts"]], ["day/index.md"])
        self.assertEqual(listed["errors"][0]["id"], "broken.md")
        for name in ("missing.md", "../outside.md", "/absolute.md", "item-record/index.md", "_index.md", "broken.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.apply({"ids": [name], "revisions": {name: "x"}, "changes": {"draft": True}})

    def test_root_markdown_sorting_and_song_code_exclusion(self):
        self.write("root.md", front='title="Root"\ndate=2026-11-03\nweight=2\n')
        self.write("pinned/index.md", front='title="Pinned"\npinned=true\ndate=2020-01-01\n')
        self.write("late/index.md", front='title="Late"\ndate=2026-12-01\nweight=0\n')
        self.write("code/index.md", body='<!-- {{< song url="https://music.163.com/song?id=1" >}} -->\n'
                   '```text\n{{< song url="https://music.163.com/song?id=2" >}}\n```\n'
                   '{{< song url="https://y.music.163.com/m/song?id=3" title="歌名" >}}\n')
        posts = self.store.list_posts()["posts"]
        self.assertEqual([post["id"] for post in posts], ["pinned/index.md", "root.md", "late/index.md", "code/index.md"])
        self.assertEqual(posts[1]["previewUrl"], "http://localhost:1313/posts/root/")
        self.assertEqual(posts[-1]["song"]["id"], "3")

    def test_noop_is_byte_identical_and_has_no_batch(self):
        path, original = self.write()
        self.assertEqual(self.store.preview(self.payload(draft=False))["count"], 0)
        self.assertEqual(self.store.apply(self.payload(draft=False)), {"updated": 0, "batch": None})
        self.assertEqual(path.read_bytes(), original)

    def test_inline_params_pinned_is_rejected_without_reformatting(self):
        path, original = self.write(front='params = { pinned = false, author = "A" }\n')
        with self.assertRaises(ValueError):
            self.store.apply(self.payload(pinned=True))
        self.assertEqual(path.read_bytes(), original)

    def test_multiline_tags_can_become_empty_without_losing_comments(self):
        path, _ = self.write(front='tags = [\n "生活", # original comment\n]\n')
        self.store.apply(self.payload(remove_tags=["生活"]))
        self.assertEqual(self.store.list_posts()["posts"][0]["tags"], [])
        self.assertIn("# original comment", path.read_text())

    def test_invalid_payload_does_not_write(self):
        path, original = self.write()
        for change in ({"draft": "false"}, {"weight": 0}, {"weight": True}, {"add_tags": [""]}, {"unknown": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.apply(self.payload(**change))
        self.assertEqual(path.read_bytes(), original)

    def test_table_comment_bracket_and_quoted_keys_are_preserved(self):
        path, _ = self.write(front='"draft" = false\n["params"] # comment with ]\npinned=false\n[cover]\nimage="x"\n')
        self.store.apply(self.payload(draft=True, pinned=True))
        self.assertIn('["params"] # comment with ]', path.read_text())
        info = self.store.list_posts()["posts"][0]
        self.assertTrue(info["draft"])
        self.assertTrue(info["pinned"])

    def test_multiline_tags_closing_on_last_item_line(self):
        self.write(front='tags=["a",\n  "b"]\n')
        self.store.apply(self.payload(add_tags=["c"]))
        self.assertEqual(self.store.list_posts()["posts"][0]["tags"], ["a", "b", "c"])

    def test_symlink_escape_is_rejected(self):
        outside = self.root / "outside.md"
        outside.write_text('+++\ntitle="outside"\n+++\n', encoding="utf-8")
        link = self.posts / "escape.md"
        try:
            link.symlink_to(outside)
        except OSError:
            if os.name != "nt":
                raise
            # Junctions exercise the reparse-point guard without developer mode.
            import _winapi
            try:
                _winapi.CreateJunction(str(self.root), str(self.posts / "linked"))
            except OSError as exc:
                self.skipTest(f"Creating junctions is not permitted in this environment: {exc}")
            link = self.posts / "linked/outside.md"
        post_id = link.relative_to(self.posts).as_posix()
        with self.assertRaises(ValueError):
            self.store.apply({"ids": [post_id], "revisions": {post_id: "x"}, "changes": {"draft": True}})

    def test_multiline_song_parameters_are_not_mistaken_for_indented_code(self):
        self.write(body='{{< song\n    title="歌曲"\n    artist="歌手"\n'
                   '    url="https://music.163.com/#/song?id=123"\n>}}\n')
        self.assertEqual(self.store.list_posts()["posts"][0]["song"],
                         {"id": "123", "title": "歌曲", "artist": "歌手",
                          "url": "https://music.163.com/#/song?id=123"})

    def test_external_edit_during_temporary_write_is_preserved(self):
        path, original = self.write()
        payload = self.payload(draft=True)
        external = original + b"saved by Typora during temporary-file write"
        atomic = self.store._atomic_write
        fsync = os.fsync
        saving_source, injected = False, False

        def watch_atomic(target, raw, *, expected=None):
            nonlocal saving_source
            saving_source = target == path
            try:
                return atomic(target, raw, expected=expected)
            finally:
                saving_source = False

        def save_external_during_fsync(fd):
            nonlocal injected
            fsync(fd)
            if saving_source and not injected:
                injected = True
                path.write_bytes(external)

        with patch.object(self.store, "_atomic_write", side_effect=watch_atomic), \
                patch(PostStore.__module__ + ".os.fsync", side_effect=save_external_during_fsync):
            with self.assertRaises(ConflictError):
                self.store.apply(payload)
        self.assertTrue(injected)
        self.assertEqual(path.read_bytes(), external)
        self.assertEqual(list(path.parent.glob(".post-manager-*.tmp")), [])
        self.assertIsNone(self.store.list_posts()["lastBatch"])

    def test_external_edit_during_undo_temporary_write_is_preserved(self):
        path, _ = self.write()
        applied = self.store.apply(self.payload(draft=True))
        external = path.read_bytes() + b"Typora edit during undo"
        fsync = os.fsync
        injected = False

        def save_external_during_fsync(fd):
            nonlocal injected
            fsync(fd)
            if not injected:
                injected = True
                path.write_bytes(external)

        with patch(PostStore.__module__ + ".os.fsync", side_effect=save_external_during_fsync):
            with self.assertRaises(ConflictError):
                self.store.undo(applied["batch"]["id"])
        self.assertEqual(path.read_bytes(), external)
        self.assertEqual(self.store.list_posts()["lastBatch"]["id"], applied["batch"]["id"])


    def test_multiple_songs_and_legacy_first_song(self):
        self.write(body='{{< song url="https://music.163.com/#/song?id=0012" title="第一首" >}}\n'
                   '`{{< song url="https://music.163.com/song?id=55" >}}`\n'
                   '{{< song url="https://example.com/song?id=67" >}}\n'
                   '{{% song artist="歌手" note="A &amp; B" url="https://y.music.163.com/m/song?id=34" %}}')
        post = self.store.list_posts()["posts"][0]
        self.assertEqual([song["id"] for song in post["songs"]], ["12", "34"])
        self.assertEqual(post["song"], post["songs"][0])
        self.assertEqual(post["songs"][1]["note"], "A & B")

    def test_health_and_thumbnail(self):
        self.write("missing/index.md", front="draft=true\n")
        path, _ = self.write(front="description='ok'\n[cover]\nimage='photo.jpg'\n",
                             body="你好 Hugo ![](lost.jpg)\n")
        for name in ("Photo.JPG", "copy.png"):
            (path.parent / name).write_bytes(b"same")
        (path.parent / "big.png").write_bytes(bytes(2 * 1024 * 1024 + 1))
        with patch("hashlib.file_digest", wraps=hashlib.file_digest) as digest:
            result = self.store.list_posts()
        self.assertEqual(digest.call_count, 2)
        health = result["health"]
        self.assertNotIn("oversizedImages", health)
        for key in ("missingCovers", "caseMismatches", "duplicateImages",
                    "brokenImages", "missingDescriptions"):
            self.assertEqual(health[key], 1, key)
        self.assertEqual(health["totalIssues"], 5)
        post = next(item for item in result["posts"] if item["id"] == "day/index.md")
        self.assertEqual(post["coverImage"], "photo.jpg")
        self.assertEqual(post["coverThumbUrl"], "/api/media/day/Photo.JPG")
        self.assertEqual(post["wordCount"], 3)
        self.assertEqual(len(post["healthIssues"]), 3)

    def test_create_and_conflicts(self):
        payload = {"date": "2024-02-29", "title": '标题 "一"', "tags": ["生活", "日记"]}
        post = self.store.create(payload)["post"]
        self.assertEqual(post["title"], payload["title"])
        self.assertEqual(post["tags"], payload["tags"])
        self.assertEqual(post["publishStatus"], "draft")
        path = self.posts / "2024-02-29/index.md"
        original = path.read_bytes()
        with self.assertRaises(ConflictError):
            self.store.create(payload)
        self.assertEqual(path.read_bytes(), original)
        self.write("2024-03-01.md")
        with self.assertRaises(ConflictError):
            self.store.create({"date": "2024-03-01"})
        for day in ("2025-02-29", "../outside", None):
            with self.assertRaises(ValueError):
                self.store.create({"date": day})
        rich = self.store.create({
            "date": "2024-03-02",
            "title": "03.02 雨夜",
            "description": "听歌写日记",
            "tags": ["Singapore", "生活"],
            "location": "Marina Bay",
            "mood": "平静",
            "weather": "小雨",
            "songUrl": "https://music.163.com/#/song?id=427416520",
            "draft": False,
        })["post"]
        self.assertEqual(rich["song"]["id"], "427416520")
        rich_text = (self.posts / "2024-03-02/index.md").read_text(encoding="utf-8")
        self.assertIn('location = "Marina Bay"', rich_text)
        self.assertIn('mood = "平静"', rich_text)
        self.assertIn('weather = "小雨"', rich_text)
        with self.assertRaises(ValueError):
            self.store.create({"date": "2024-03-03", "songUrl": "https://example.com/not-netease"})

    def test_publication_dates(self):
        self.write("a.md", front="date=2000-01-01\n")
        self.write("b.md", front="publishDate=2999-01-01\n")
        self.write("c.md", front="expiryDate=2001-01-01\n")
        self.assertEqual({p["id"]: p["publishStatus"] for p in self.store.list_posts()["posts"]},
                         {"a.md": "published", "b.md": "scheduled", "c.md": "expired"})

    def test_site_style_preserves_config(self):
        path = self.root / "hugo.toml"
        self.assertEqual(site_config.read_style(self.root), "journal")
        raw = b"\xef\xbb\xbf[params]\r\n  defaultStyle = 'glass' # keep\r\n[other]\r\ndefaultStyle='other'\r\n"
        path.write_bytes(raw)
        self.assertEqual(site_config.read_style(self.root), "glass")
        self.assertEqual(site_config.write_style(self.root, "zine"), "zine")
        with self.assertRaises(ValueError):
            site_config.write_style(self.root, "unknown")
        self.assertEqual(path.read_bytes(), raw.replace(b"glass", b"zine"))
        self.assertEqual(self.store.list_posts()["siteStyle"], "zine")
        path.write_bytes(b"[params]\n[params.nested]\n")
        site_config.write_style(self.root, "glass")
        self.assertEqual(site_config.read_style(self.root), "glass")


if __name__ == "__main__":
    unittest.main()
