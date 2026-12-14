"""HTTP integration checks; all modified articles live in temporary directories."""

import json
import io
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

if __package__:
    from .server import Image, ManagerServer
    from .store import PostStore
else:
    from server import Image, ManagerServer
    from store import PostStore


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.article = self.root / "content/posts/2026-01-01/index.md"
        self.article.parent.mkdir(parents=True)
        self.original = (
            "+++\r\n"
            "title = '测试文章'\r\n"
            "date = '2026-01-01T12:00:00+08:00'\r\n"
            "draft = false\r\n"
            "tags = ['生活']\r\n"
            "[cover]\r\n"
            "image = 'cover.jpg'\r\n"
            "+++\r\n\r\n正文不可更改。\r\n"
        ).encode("utf-8")
        self.article.write_bytes(self.original)
        self.server = ManagerServer(("127.0.0.1", 0), PostStore(self.root))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path, payload=None, headers=None):
        request_headers = dict(headers or {})
        data = None
        if payload is not None:
            request_headers.setdefault("Content-Type", "application/json")
            request_headers.setdefault("X-Post-Manager-Token", self.server.token)
            data = json.dumps(payload).encode("utf-8")
        request = Request(self.base + path, data=data, headers=request_headers)
        try:
            response = self.client.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            content = response.read()
            if response.headers.get_content_type() == "application/json":
                content = json.loads(content)
            return response.status, content

    def payload(self):
        status, listing = self.request("/api/posts")
        self.assertEqual(status, 200)
        post = listing["posts"][0]
        return {
            "ids": [post["id"]],
            "revisions": {post["id"]: post["revision"]},
            "changes": {"draft": True, "pinned": True, "weight": 2, "add_tags": ["研究"]},
        }

    def test_page_token_and_static_assets(self):
        status, page = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(self.server.token.encode("ascii"), page)
        self.assertNotIn(b"__POST_MANAGER_TOKEN__", page)
        for asset in ("/app.js", "/styles.css"):
            self.assertEqual(self.request(asset)[0], 200)
        self.assertEqual(self.request("/hugo.toml")[0], 404)

    def test_preview_apply_and_undo(self):
        payload = self.payload()
        status, preview = self.request("/api/preview", payload)
        self.assertEqual(status, 200)
        self.assertEqual(preview["count"], 1)
        self.assertEqual(self.article.read_bytes(), self.original)
        status, applied = self.request("/api/apply", payload)
        self.assertEqual(status, 200)
        self.assertEqual(applied["updated"], 1)
        self.assertNotEqual(self.article.read_bytes(), self.original)
        status, undone = self.request("/api/undo", {"batch_id": applied["batch"]["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(undone["restored"], 1)
        self.assertEqual(self.article.read_bytes(), self.original)

    def test_reject_cross_origin_and_missing_token(self):
        payload = self.payload()
        self.assertEqual(
            self.request("/api/apply", payload, {"X-Post-Manager-Token": ""})[0], 403
        )
        self.assertEqual(
            self.request("/api/apply", payload, {"Origin": "https://example.com"})[0], 403
        )
        self.assertEqual(self.request("/api/posts", headers={"Host": "example.com"})[0], 403)
        self.assertEqual(self.article.read_bytes(), self.original)

    def test_reject_stale_revision_and_invalid_body(self):
        payload = self.payload()
        self.article.write_bytes(self.original + "新增内容。\r\n".encode("utf-8"))
        self.assertEqual(self.request("/api/apply", payload)[0], 409)
        self.assertEqual(self.request("/api/apply", {"ids": "invalid"})[0], 400)


    def test_listing_and_media(self):
        cover = self.article.parent / "cover.jpg"
        if Image:
            Image.new("RGB", (960, 540)).save(cover)
        else:
            cover.write_bytes(b"preview")
        status, listing = self.request("/api/posts")
        self.assertEqual(status, 200)
        self.assertEqual(listing["siteStyle"], "journal")
        self.assertEqual(listing["health"]["missingCovers"], 0)
        post = listing["posts"][0]
        self.assertTrue({"songs", "publishStatus", "coverImage", "coverThumbUrl",
                         "healthIssues", "wordCount"} <= post.keys())
        status, image = self.request(post["coverThumbUrl"])
        self.assertEqual(status, 200)
        if Image:
            with Image.open(io.BytesIO(image)) as preview:
                self.assertEqual(preview.size, (480, 270))
        else:
            self.assertEqual(image, cover.read_bytes())
        self.assertEqual(self.request(post["coverThumbUrl"], headers={"Host": "example.org"})[0], 403)

    def test_media_blocks_unsafe_paths(self):
        (self.root / "content/private.jpg").write_bytes(b"private")
        (self.article.parent / "bad.svg").write_bytes(b"<svg/>")
        for path in ("../private.jpg", "%2e%2e%2fprivate.jpg", "..%5Cprivate.jpg",
                     "C%3A/private.jpg", "2026-01-01/index.md", "2026-01-01/bad.svg",
                     "%2Fprivate.jpg", "missing.png", "%00.jpg", "%FF.png"):
            with self.subTest(path=path):
                self.assertEqual(self.request("/api/media/" + path)[0], 404)

    def test_media_rejects_linked_directory(self):
        outside = self.root / "private"
        outside.mkdir()
        (outside / "secret.jpg").write_bytes(b"secret")
        link = self.article.parent / "linked"
        try:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Creating links is not permitted in this environment: {exc}")
        self.assertTrue((link / "secret.jpg").is_file())
        self.assertEqual(self.request("/api/media/2026-01-01/linked/secret.jpg")[0], 404)

    def test_create_and_style(self):
        headers = {"Origin": self.base}
        payload = {"date": "2026-02-03"}
        status, created = self.request("/api/create", payload, headers)
        self.assertEqual(status, 200)
        self.assertEqual(created["id"], "2026-02-03/index.md")
        self.assertEqual(created["post"]["title"], "02.03")
        self.assertEqual(self.request("/api/create", payload, headers)[0], 409)
        self.assertEqual(self.request("/api/create", {"date": "2026-02-30"}, headers)[0], 400)
        self.assertEqual(self.request("/api/site-style", {"style": "glass"}, headers),
                         (200, {"siteStyle": "glass"}))
        self.assertEqual(self.request("/api/site-style", {"style": "bad"}, headers)[0], 400)
        self.assertEqual(self.request("/api/posts")[1]["siteStyle"], "glass")

    def test_git_status_and_publish(self):
        # Non-git directory reports available=False cleanly.
        status, info = self.request("/api/git/status")
        self.assertEqual(status, 200)
        self.assertFalse(info["available"])

        # Auth checks on /api/git/publish.
        self.assertEqual(self.request("/api/git/publish", {"message": "x", "push": False})[0], 403)
        self.assertEqual(
            self.request("/api/git/publish", {"message": "x", "push": False},
                         {"Origin": "https://evil.example"})[0], 403
        )

        # Initialize isolated local repo inside temp directory.
        def run_git(cwd, *args):
            proc = subprocess.run(["git", "-C", str(cwd), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if proc.returncode:
                raise AssertionError(f"git {args} failed ({proc.returncode}): {proc.stderr}")
        run_git(self.root, "init", "-b", "main")
        run_git(self.root, "config", "user.name", "Tester")
        run_git(self.root, "config", "user.email", "tester@example.com")

        status, st = self.request("/api/git/status")
        self.assertEqual(status, 200)
        self.assertTrue(st["available"])
        self.assertEqual(st["branch"], "main")
        self.assertGreaterEqual(st["dirtyCount"], 1)

        headers = {"Origin": self.base}
        status, res = self.request("/api/git/publish", {"message": "Initial essay", "push": False}, headers)
        self.assertEqual(status, 200)
        self.assertTrue(res["committed"])
        self.assertFalse(res["pushed"])
        self.assertTrue(res["commitHash"])

        # Auto-generated message + push branch (stub only the push subprocess for sandbox portability).
        import git_ops
        real_git = git_ops._git
        pushed_calls = []
        def stub_git(root, *args, **kwargs):
            if args == ("push",):
                pushed_calls.append(root)
                return ""
            return real_git(root, *args, **kwargs)

        (self.root / "note.txt").write_text("hello", encoding="utf-8")
        with patch.object(git_ops, "_git", side_effect=stub_git):
            status, res2 = self.request("/api/git/publish", {"message": "", "push": True}, headers)
        self.assertEqual(status, 200)
        self.assertTrue(res2["committed"])
        self.assertTrue(res2["pushed"])
        self.assertIn("Update essays", res2["message"])
        self.assertEqual(len(pushed_calls), 1)

        # Async streaming progress API + cancel auth guard.
        self.assertEqual(self.request("/api/git/publish/start", {"message": "", "push": False})[0], 403)
        self.assertEqual(self.request("/api/git/publish/cancel", {})[0], 403)
        (self.root / "note2.txt").write_text("stream", encoding="utf-8")
        status, started = self.request("/api/git/publish/start", {"message": "Async test", "push": False}, headers)
        self.assertEqual(status, 200)
        import time
        for _ in range(40):
            status, prog = self.request("/api/git/publish/status")
            self.assertEqual(status, 200)
            if prog.get("done"):
                break
            time.sleep(0.05)
        self.assertTrue(prog["done"])
        self.assertTrue(prog["ok"])
        self.assertEqual(prog["percent"], 100)
        self.assertTrue(prog["committed"])

    def test_new_writes_require_origin_host_token(self):
        for route, payload in (("/api/create", {"date": "2026-02-03"}),
                               ("/api/site-style", {"style": "glass"})):
            for headers in ({}, {"Origin": "https://example.com"}, {"Origin": self.base + "/path"},
                            {"Origin": self.base, "Host": "example.com"},
                            {"Origin": self.base, "X-Post-Manager-Token": ""}):
                with self.subTest(route=route, headers=headers):
                    self.assertEqual(self.request(route, payload, headers)[0], 403)
        self.assertFalse((self.root / "hugo.toml").exists())
        self.assertFalse((self.root / "content/posts/2026-02-03").exists())


if __name__ == "__main__":
    unittest.main()
