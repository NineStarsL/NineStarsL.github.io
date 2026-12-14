"""Local-only UI for managing Hugo posts. Requires Python 3.11 or newer."""

from __future__ import annotations

import argparse
import html
import io
import json
import secrets
import sys
import threading
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11 or newer is required.")

if __package__:
    from .git_ops import cancel_publish, git_publish, git_status, publish_progress, start_publish
    from .health import IMAGE_TYPES
    from .store import ConflictError, PostStore
else:
    from git_ops import cancel_publish, git_publish, git_status, publish_progress, start_publish
    from health import IMAGE_TYPES
    from store import ConflictError, PostStore

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None


WEB_ROOT = Path(__file__).resolve().parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
MAX_BODY = 1024 * 1024


def _thumbnail(path):
    mime = IMAGE_TYPES[path.suffix.lower()]
    with path.open("rb") as stream:
        if Image is not None:
            try:
                with Image.open(stream, formats=("JPEG", "PNG", "WEBP", "GIF", "BMP", "ICO", "AVIF")
                                if "AVIF" in Image.registered_extensions().values()
                                else ("JPEG", "PNG", "WEBP", "GIF", "BMP", "ICO")) as picture:
                    if max(picture.size) > 480:
                        picture.thumbnail((480, 480))
                        output = io.BytesIO()
                        ImageOps.exif_transpose(picture).convert("RGBA").save(output, "PNG")
                        return output.getvalue(), "image/png"
            except Image.DecompressionBombError as exc:
                raise ValueError("Image too large") from exc
            except Image.UnidentifiedImageError:
                pass
            stream.seek(0)
        return stream.read(), mime


class ManagerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, store, web_root=WEB_ROOT):
        self.store = store
        self.web_root = Path(web_root)
        self.token = secrets.token_urlsafe(32)
        self.store_lock = threading.RLock()
        super().__init__(address, ManagerHandler)


class ManagerHandler(BaseHTTPRequestHandler):
    server_version = "LocalPostManager/1.0"

    def _valid_host(self, value):
        port = self.server.server_port
        return value.lower() in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _check_host(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or not self._valid_host(hosts[0]):
            self._json(HTTPStatus.FORBIDDEN, {"error": "只允许从本机管理地址访问。"})
            return False
        return True

    def _send(self, status, data=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def _json(self, status, data):
        self._send(
            status,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._check_host():
            return
        route = urlsplit(self.path).path
        try:
            if route == "/api/posts":
                with self.server.store_lock:
                    self._json(HTTPStatus.OK, self.server.store.list_posts())
            elif route == "/api/git/status":
                self._json(HTTPStatus.OK, git_status(self.server.store.root))
            elif route == "/api/git/publish/status":
                self._json(HTTPStatus.OK, publish_progress())
            elif route.startswith("/api/media/"):
                try:
                    name = unquote(route.removeprefix("/api/media/"), errors="strict")
                    path = self.server.store.media_path(name)
                    content, media_type = _thumbnail(path)
                except (OSError, ValueError, RuntimeError):
                    self._json(HTTPStatus.NOT_FOUND, {"error": "图片不存在或不可访问。"})
                    return
                self._send(HTTPStatus.OK, content, media_type)
            elif route in STATIC_FILES:
                name, media_type = STATIC_FILES[route]
                content = (self.server.web_root / name).read_bytes()
                if name == "index.html":
                    content = content.replace(
                        b"__POST_MANAGER_TOKEN__",
                        html.escape(self.server.token, quote=True).encode("ascii"),
                    )
                self._send(HTTPStatus.OK, content, media_type)
            elif route == "/favicon.ico":
                self._send(HTTPStatus.NO_CONTENT)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "未找到该页面。"})
        except (OSError, ValueError):
            traceback.print_exc()
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "无法读取本地文件。"})

    def do_POST(self):
        if not self._check_host():
            return
        route = urlsplit(self.path).path
        origins = self.headers.get_all("Origin", [])
        if (origins or route in {"/api/create", "/api/site-style", "/api/git/publish", "/api/git/publish/start", "/api/git/publish/cancel"}) and (
            len(origins) != 1 or origins[0].lower() != "http://" + self.headers["Host"].lower()
        ):
            self._json(HTTPStatus.FORBIDDEN, {"error": "请在本机管理页面操作。"})
            return
        tokens = self.headers.get_all("X-Post-Manager-Token", [])
        try:
            valid_token = len(tokens) == 1 and secrets.compare_digest(tokens[0], self.server.token)
        except TypeError:
            valid_token = False
        if not valid_token:
            self._json(HTTPStatus.FORBIDDEN, {"error": "管理页面已过期，请刷新后重试。"})
            return
        if route not in {"/api/preview", "/api/apply", "/api/undo", "/api/create", "/api/site-style", "/api/git/publish", "/api/git/publish/start", "/api/git/publish/cancel"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "未知操作。"})
            return
        if self.headers.get_content_type() != "application/json":
            self._json(HTTPStatus.BAD_REQUEST, {"error": "请求必须使用 JSON 格式。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("请求内容为空或过大。")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("请求内容必须是对象。")
            if route == "/api/git/publish/start":
                if payload.keys() - {"message", "push"}:
                    raise ValueError("仅支持 message 和 push 参数。")
                try:
                    result = start_publish(self.server.store.root, **payload)
                except RuntimeError as error:
                    raise ConflictError(str(error)) from error
                self._json(HTTPStatus.OK, result)
                return
            if route == "/api/git/publish/cancel":
                self._json(HTTPStatus.OK, cancel_publish())
                return
            with self.server.store_lock:
                if route == "/api/preview":
                    result = self.server.store.preview(payload)
                elif route == "/api/apply":
                    result = self.server.store.apply(payload)
                elif route == "/api/git/publish":
                    if payload.keys() - {"message", "push"}:
                        raise ValueError("仅支持 message 和 push 参数。")
                    result = git_publish(self.server.store.root, **payload)
                    if result.get("error"):
                        self._json(HTTPStatus.INTERNAL_SERVER_ERROR, result)
                        return
                elif route == "/api/create":
                    result = self.server.store.create(payload)
                elif route == "/api/site-style":
                    result = self.server.store.set_site_style(payload.get("style", payload.get("defaultStyle")))
                else:
                    result = self.server.store.undo(payload.get("batch_id"))
            self._json(HTTPStatus.OK, result)
        except ConflictError as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
        except (ValueError, UnicodeError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except FileNotFoundError as error:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(error)})
        except Exception:
            traceback.print_exc()
            self._json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "操作未完成，请查看启动窗口中的错误信息。"},
            )

    def log_message(self, format, *args):
        if "/api/git/publish/status" in (format % args):
            return
        print(f"[{self.log_date_time_string()}] {format % args}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    project = args.root.resolve()
    if not (project / "content" / "posts").is_dir():
        parser.error(f"Posts directory not found: {project / 'content' / 'posts'}")
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535")
    store = PostStore(project)
    try:
        server = ManagerServer(("127.0.0.1", args.port), store)
    except OSError:
        if args.port != 8765:
            raise
        server = ManagerServer(("127.0.0.1", 0), store)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Project: {project}\nLocal: {url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nPost manager stopped.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
