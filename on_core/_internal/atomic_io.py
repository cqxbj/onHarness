"""Atomic file write helper with owner-only permissions."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    mode: int = 0o600,
    dir_mode: int = 0o700,
) -> None:
    """Atomically write ``data`` to ``path`` via a private temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(dir_mode)
    except OSError:
        pass
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            path.chmod(mode)
        except OSError:
            pass
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
