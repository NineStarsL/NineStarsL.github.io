"""Git operations confined to the configured project worktree, with live push progress."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.request import getproxies

SINGAPORE = timezone(timedelta(hours=8))
_DEFAULT_TIMEOUT = 120
_PUSH_TIMEOUT = 900
_JOB_LOCK = threading.RLock()
_ACTIVE_PROC: subprocess.Popen | None = None
_JOB_STATE: dict = {
    "running": False,
    "done": False,
    "ok": False,
    "cancelled": False,
    "stage": "",
    "percent": 0,
    "detail": "",
    "logs": [],
    "committed": False,
    "pushed": False,
    "message": "",
    "commitHash": "",
    "output": "",
    "error": "",
}


def _sanitize(text: str) -> str:
    return re.sub(r"(https?://)[^/\s]+@", r"\1***@", text)


def _has_git_proxy(root) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "config", "--get-regexp", r"^http(\..+)?\.proxy$"],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except OSError:
        return False


def _git_env(root=None, *, use_system_proxy: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(name, None)
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    if use_system_proxy and not (env.get("HTTPS_PROXY") or env.get("https_proxy") or env.get("HTTP_PROXY") or env.get("http_proxy")):
        if root is None or not _has_git_proxy(root):
            try:
                proxies = getproxies()
            except Exception:
                proxies = {}
            http_proxy = proxies.get("http") or proxies.get("https")
            https_proxy = proxies.get("https") or proxies.get("http")
            if http_proxy:
                env["HTTP_PROXY"] = http_proxy
            if https_proxy:
                env["HTTPS_PROXY"] = https_proxy
    return env


def _git(root, *args, timeout=_DEFAULT_TIMEOUT, use_system_proxy: bool = False):
    # Avoid discovering a parent repository or inheriting a different index.
    if not (Path(root) / ".git").exists():
        raise RuntimeError("项目根目录不是 Git 工作区。")
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            env=_git_env(root, use_system_proxy=use_system_proxy),
            stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git {args[0]} 超时，请刷新状态后重试。") from exc
    except OSError as exc:
        raise RuntimeError(f"无法运行 Git，请检查安装和权限。{exc}") from exc
    if proc.returncode:
        detail = _sanitize((proc.stderr or proc.stdout).strip())
        raise RuntimeError(f"git {args[0]} 失败。{detail}")
    return proc.stdout


def _status(root):
    # -z preserves whitespace and Unicode, with rename destinations first.
    records = iter(_git(root, "status", "--porcelain=v1", "-b", "-z", "-uall",
                        "--ahead-behind").split("\0"))
    header = next(records)[3:]
    unborn = header.startswith(("No commits yet on ", "Initial commit on "))
    branch = header.removeprefix("No commits yet on ").removeprefix("Initial commit on ")
    branch = branch.partition("...")[0]
    ahead = re.search(r"\[ahead (\d+)", header)
    count = int(ahead[1]) if ahead else 0
    if not unborn and ("..." not in header or header.endswith("[gone]")):
        # A first push can fail before an upstream is configured.
        count = int(_git(root, "rev-list", "--count", "HEAD", "--not", "--remotes"))
    files = []
    staged = unstaged = untracked = 0
    for record in records:
        if not record:
            continue
        xy = record[:2]
        files.append({"status": xy, "path": record[3:]})
        if "R" in xy or "C" in xy:
            next(records)
        if xy == "??":
            untracked += 1
        else:
            staged += xy[0] != " "
            unstaged += xy[1] != " "
    return dict(available=True, branch=branch, ahead=count, dirtyCount=len(files),
                staged=staged, unstaged=unstaged, untracked=untracked, files=files)


def git_status(root):
    try:
        return _status(root)
    except RuntimeError as exc:
        return dict(available=False, branch="", ahead=0, dirtyCount=0, staged=0,
                    unstaged=0, untracked=0, files=[], error=str(exc))


def git_publish(root, message="", push=True):
    if not isinstance(message, str) or "\0" in message or not isinstance(push, bool):
        raise ValueError("提交说明必须是有效文本，push 必须是布尔值。")
    message = message.strip() or datetime.now(SINGAPORE).strftime("Update essays %Y-%m-%d %H:%M")
    result = dict(committed=False, pushed=False, message=message, commitHash="", output="")
    try:
        _git(root, "add", "-A")
        status = _status(root)
        if status["staged"]:
            _git(root, "commit", "-m", message)
            result["committed"] = True
            result["commitHash"] = _git(root, "rev-parse", "HEAD").strip()
            result["output"] = f"已提交 {result['commitHash'][:10]} · {message}。"
        elif not status["ahead"]:
            result["output"] = "没有待提交的变更或待推送的提交。"
            return result
        elif not push:
            result["output"] = f"没有新变更，仍有 {status['ahead']} 个提交待推送。"
        if push:
            _git(root, "push", timeout=_PUSH_TIMEOUT, use_system_proxy=True)
            result["pushed"] = True
            result["output"] += "已推送到远程。"
    except RuntimeError as exc:
        result["output"] += str(exc)
        result["error"] = result["output"]
    return result


def _update_job(**fields):
    with _JOB_LOCK:
        _JOB_STATE.update(fields)


def _append_log(line: str):
    clean = _sanitize(line.strip())
    if not clean:
        return
    with _JOB_LOCK:
        logs = list(_JOB_STATE["logs"])
        if logs and clean.split(":")[0] == logs[-1].split(":")[0] and "%" in clean and "%" in logs[-1]:
            logs[-1] = clean
        else:
            logs.append(clean)
        _JOB_STATE["logs"] = logs[-30:]


def _parse_push_line(line: str, base_pct: float = 16.0, span_pct: float = 82.0, prefix: str = ""):
    clean = _sanitize(line.strip())
    if not clean:
        return
    _append_log(clean)
    pct_match = re.search(r"(\d{1,3})%", clean)
    pct = min(100, int(pct_match.group(1))) if pct_match else None
    tag = f"{prefix} " if prefix else ""
    if "Enumerating objects" in clean:
        val = int(base_pct + span_pct * 0.05)
        _update_job(stage=f"{tag}正在统计待上传对象…", percent=max(_JOB_STATE["percent"], val), detail=clean)
    elif "Counting objects" in clean:
        val = int(base_pct + span_pct * (0.05 + (pct or 0) * 0.0015))
        _update_job(stage=f"{tag}正在计算对象…", percent=max(_JOB_STATE["percent"], val), detail=clean)
    elif "Compressing objects" in clean:
        val = int(base_pct + span_pct * (0.20 + (pct or 0) * 0.0020))
        _update_job(stage=f"{tag}正在压缩文件…", percent=max(_JOB_STATE["percent"], val), detail=clean)
    elif "Writing objects" in clean:
        val = int(base_pct + span_pct * (0.40 + (pct or 0) * 0.0056))
        _update_job(stage=f"{tag}正在上传到远程", percent=max(_JOB_STATE["percent"], val), detail=clean)
    elif "Resolving deltas" in clean:
        val = int(base_pct + span_pct * 0.98)
        _update_job(stage=f"{tag}远程仓库正在校验…", percent=max(_JOB_STATE["percent"], val), detail=clean)
    else:
        _update_job(detail=clean)


def _run_push_cmd(root, push_args: list[str], *, base_pct: float = 16.0, span_pct: float = 82.0, prefix: str = ""):
    global _ACTIVE_PROC
    if not (Path(root) / ".git").exists():
        raise RuntimeError("项目根目录不是 Git 工作区。")
    env = _git_env(root, use_system_proxy=True)
    proxy_note = env.get("HTTPS_PROXY") or env.get("HTTP_PROXY")
    if proxy_note and not any("使用系统代理" in item for item in _JOB_STATE["logs"]):
        _append_log(f"[自动继承系统代理] {_sanitize(proxy_note)}")
    try:
        proc = subprocess.Popen(
            ["git", "-C", str(root), *push_args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
    except OSError as exc:
        raise RuntimeError(f"无法运行 Git，请检查安装和权限。{exc}") from exc

    with _JOB_LOCK:
        _ACTIVE_PROC = proc

    deadline = time.monotonic() + _PUSH_TIMEOUT
    buf = bytearray()
    collected: list[str] = []
    timed_out = False
    try:
        stream = proc.stdout
        assert stream is not None
        while True:
            if time.monotonic() > deadline:
                timed_out = True
                proc.terminate()
                break
            chunk = stream.read(256)
            if not chunk:
                break
            for byte in chunk:
                if byte in (10, 13):  # \n or \r
                    if buf:
                        text = buf.decode("utf-8", errors="replace")
                        buf.clear()
                        collected.append(text)
                        _parse_push_line(text, base_pct=base_pct, span_pct=span_pct, prefix=prefix)
                else:
                    buf.append(byte)
        if buf:
            text = buf.decode("utf-8", errors="replace")
            collected.append(text)
            _parse_push_line(text, base_pct=base_pct, span_pct=span_pct, prefix=prefix)
        returncode = proc.wait(timeout=10)
    finally:
        with _JOB_LOCK:
            _ACTIVE_PROC = None

    if timed_out:
        raise RuntimeError("git push 超时（超过 15 分钟），请检查网络后重试。")
    with _JOB_LOCK:
        if _JOB_STATE.get("cancelled"):
            raise RuntimeError("已手动取消推送。")
    if returncode:
        tail = _sanitize(" ".join(collected[-4:]).strip())
        raise RuntimeError(f"git push 失败。{tail}")


def _ahead_commits(root) -> list[tuple[str, str]]:
    """Return oldest-first list of (sha, subject) commits ahead of upstream."""
    try:
        out = _git(root, "rev-list", "--reverse", "--format=%H %s", "@{u}..HEAD")
    except RuntimeError:
        return []
    commits = []
    for line in out.splitlines():
        if line.startswith("commit "):
            continue
        if " " in line:
            sha, subject = line.split(" ", 1)
            commits.append((sha.strip(), subject.strip()))
    return commits


def _run_push_stream(root, branch: str):
    commits = _ahead_commits(root)
    if len(commits) > 1 and branch:
        total = len(commits)
        span = 82.0 / total
        for idx, (sha, subject) in enumerate(commits):
            base = 16.0 + idx * span
            prefix = f"[{idx + 1}/{total}]"
            _update_job(stage=f"{prefix} 推送 {subject[:36]}…", percent=int(base), detail=f"commit {sha[:8]}")
            _append_log(f"$ git push --progress origin {sha[:8]}:refs/heads/{branch}")
            _run_push_cmd(
                root,
                ["push", "--progress", "origin", f"{sha}:refs/heads/{branch}"],
                base_pct=base,
                span_pct=span,
                prefix=prefix,
            )
    else:
        _append_log("$ git push --progress")
        _run_push_cmd(root, ["push", "--progress"], base_pct=16.0, span_pct=82.0)


def publish_progress() -> dict:
    with _JOB_LOCK:
        return {**_JOB_STATE, "logs": list(_JOB_STATE["logs"])}


def cancel_publish() -> dict:
    with _JOB_LOCK:
        if not _JOB_STATE["running"]:
            return publish_progress()
        _JOB_STATE["cancelled"] = True
        _JOB_STATE["stage"] = "正在取消…"
        proc = _ACTIVE_PROC
    if proc is not None:
        try:
            proc.terminate()
        except OSError:
            pass
    return publish_progress()


def start_publish(root, message="", push=True) -> dict:
    if not isinstance(message, str) or "\0" in message or not isinstance(push, bool):
        raise ValueError("提交说明必须是有效文本，push 必须是布尔值。")
    clean_msg = message.strip() or datetime.now(SINGAPORE).strftime("Update essays %Y-%m-%d %H:%M")

    with _JOB_LOCK:
        if _JOB_STATE["running"]:
            raise RuntimeError("已有 Git 发布任务正在进行中，请等待完成或先取消。")
        _JOB_STATE.update({
            "running": True,
            "done": False,
            "ok": False,
            "cancelled": False,
            "stage": "准备开始…",
            "percent": 4,
            "detail": "",
            "logs": [],
            "committed": False,
            "pushed": False,
            "message": clean_msg,
            "commitHash": "",
            "output": "",
            "error": "",
        })

    def worker():
        output_parts: list[str] = []
        try:
            _update_job(stage="正在暂存变更 (git add -A)…", percent=8, detail="扫描工作区文件…")
            _append_log("$ git add -A")
            _git(root, "add", "-A")
            status = _status(root)
            if status["staged"]:
                _update_job(stage="正在提交到本地仓库 (git commit)…", percent=14, detail=clean_msg)
                _append_log(f'$ git commit -m "{clean_msg}"')
                _git(root, "commit", "-m", clean_msg)
                commit_hash = _git(root, "rev-parse", "HEAD").strip()
                part = f"已提交 {commit_hash[:10]} · {clean_msg}。"
                output_parts.append(part)
                _append_log(part)
                _update_job(committed=True, commitHash=commit_hash)
            elif not status["ahead"]:
                msg = "没有待提交的变更或待推送的提交。"
                _update_job(running=False, done=True, ok=True, stage="已是最新状态", percent=100, detail=msg, output=msg)
                return
            elif not push:
                msg = f"没有新变更，仍有 {status['ahead']} 个提交待推送。"
                _update_job(running=False, done=True, ok=True, stage="检查完成", percent=100, detail=msg, output=msg)
                return

            if push:
                _update_job(stage="正在连接远程仓库…", percent=16, detail="等待 GitHub 响应…")
                _run_push_stream(root, status.get("branch", ""))
                output_parts.append("已推送到远程，GitHub Actions 将自动部署。")
                _update_job(pushed=True)

            final_out = "".join(output_parts)
            _update_job(running=False, done=True, ok=True, stage="发布完成", percent=100, detail=final_out, output=final_out)
        except Exception as exc:
            err = "".join(output_parts) + str(exc)
            _append_log(str(exc))
            _update_job(running=False, done=True, ok=False, stage="操作未完成", detail=str(exc), output=err, error=err)

    threading.Thread(target=worker, daemon=True).start()
    return publish_progress()
