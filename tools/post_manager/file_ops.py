"""Shared filesystem safeguards for posts and site configuration."""
import os
import stat
import tempfile
from pathlib import Path


class ConflictError(RuntimeError):
    """The selected files changed since the caller read them."""


def is_link(path: Path) -> bool:
    """Reject symlinks and Windows reparse points, including junctions on 3.11."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def atomic_write(path: Path, raw: bytes, *, expected: bytes | None = None, create=False) -> None:
    fd, name = tempfile.mkstemp(prefix=".post-manager-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        if not create and path.exists():
            os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # Recheck after preparing/fsyncing the temporary file, as close to
        # replace as possible. Editors outside this process do not share
        # our lock; this detects edits made while the temp file was written.
        if expected is not None:
            try:
                current = path.read_bytes()
            except OSError as exc:
                raise ConflictError("Post became unavailable while saving: " + str(path)) from exc
            if current != expected:
                raise ConflictError("Post changed while saving: " + str(path))
        if create:
            # Publish exclusively so a competing creator always wins.
            try:
                os.link(temporary, path)
            except FileExistsError as exc:
                raise ConflictError("File already exists: " + str(path)) from exc
            except PermissionError:
                try:
                    out_fd = os.open(
                        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666
                    )
                except FileExistsError as exc:
                    raise ConflictError("File already exists: " + str(path)) from exc
                with os.fdopen(out_fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
        else:
            os.replace(temporary, path)
    finally:
        if fd != -1:
            os.close(fd)
        temporary.unlink(missing_ok=True)
