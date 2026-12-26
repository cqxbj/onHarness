"""Application persistence: user paths, JSON documents, and atomic writes.

This is the single physical write outlet for core-owned persisted data.
Callers keep their own schemas and prepare payloads; this module owns path
layout, JSON formatting, merge/create/replace semantics, file permissions,
and atomic replacement.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

APP_DIR = ".on-harness"  # checkout-local dir in dev and per-project data
APP_NAME = "onHarness"  # packaged per-user dir on macOS / Windows
XDG_APP_NAME = "on-harness"  # packaged per-user dir on Linux
CONFIG_NAME = "config.json"
PERMISSIONS_NAME = "permissions.json"
MCP_NAME = "mcp.json"
SESSIONS_DIR_NAME = "sessions"
SKILLS_DIR_NAME = "skills"
MEMORIES_DIR_NAME = "memories"
OUTPUTS_DIR_NAME = "outputs"

WriteMode = Literal["replace", "merge", "create"]


def _is_windows() -> bool:
    return os.name == "nt"


def _is_packaged() -> bool:
    """Whether this process runs from a packaged build, not a source checkout.

    ``flet build`` embeds CPython through the Flet runtime, which marks the
    process with ``FLET_PLATFORM``; PyInstaller-based builds (``flet pack``)
    set ``sys.frozen`` and ``sys._MEIPASS``.
    """
    return (
        bool(getattr(sys, "frozen", False))
        or hasattr(sys, "_MEIPASS")
        or "FLET_PLATFORM" in os.environ
    )


def user_dir() -> Path:
    """Return the active application data directory.

    Anything that is not a packaged build is a development run
    (``python -m on_desktop``, ``python src/main.py``, tests, scripts) and keeps
    its files in ``<repo>/.on-harness``. Packaged builds use the per-user
    platform data directory (never inside the app bundle):
    - macOS: ``~/Library/Application Support/onHarness``
    - Windows: ``%APPDATA%\\onHarness``
    - Linux/other: ``$XDG_DATA_HOME/on-harness`` (or ``~/.local/share/on-harness``)
    """
    if not _is_packaged():
        # Locate the checkout root by its project metadata, not by a fixed
        # number of parent hops, so moving this module cannot change the path.
        here = Path(__file__).resolve()
        root = next(
            (parent for parent in here.parents if (parent / "pyproject.toml").is_file()),
            here.parents[4],
        )
        return root / APP_DIR
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if _is_windows():
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "share"
    return base / XDG_APP_NAME


def config_path() -> Path:
    return user_dir() / CONFIG_NAME


def permissions_path() -> Path:
    return user_dir() / PERMISSIONS_NAME


def mcp_path() -> Path:
    return user_dir() / MCP_NAME


def sessions_dir() -> Path:
    return user_dir() / SESSIONS_DIR_NAME


def skills_dir() -> Path:
    return user_dir() / SKILLS_DIR_NAME


def memories_dir() -> Path:
    """Return the directory holding one JSON record per long-term memory."""
    return user_dir() / MEMORIES_DIR_NAME


def outputs_dir(session_id: str, *, subagent: bool = False) -> Path:
    """Return the per-session scratch directory for spilled tool output."""
    if subagent:
        return Path(tempfile.gettempdir()) / f"on-harness-subagent-{session_id}"
    return sessions_dir() / session_id / OUTPUTS_DIR_NAME


def temporary_outputs_dir(session_id: str) -> Path:
    """Return an OS temp directory for spilled output of a standalone session."""
    return Path(tempfile.gettempdir()) / f"on-harness-session-{session_id}"


@dataclass(frozen=True, slots=True)
class DataPaths:
    """Per-Engine persisted directory layout rooted at one data directory."""

    root: Path

    @classmethod
    def default(cls) -> DataPaths:
        return cls(user_dir())

    @classmethod
    def from_dir(cls, directory: Path | str) -> DataPaths:
        return cls(Path(directory).expanduser().resolve())

    @property
    def config_path(self) -> Path:
        return self.root / CONFIG_NAME

    @property
    def permissions_path(self) -> Path:
        return self.root / PERMISSIONS_NAME

    @property
    def mcp_path(self) -> Path:
        return self.root / MCP_NAME

    @property
    def sessions_dir(self) -> Path:
        return self.root / SESSIONS_DIR_NAME

    @property
    def skills_dir(self) -> Path:
        return self.root / SKILLS_DIR_NAME

    @property
    def memories_dir(self) -> Path:
        return self.root / MEMORIES_DIR_NAME

    def outputs_dir(self, session_id: str, *, subagent: bool = False) -> Path:
        if subagent:
            return Path(tempfile.gettempdir()) / f"on-harness-subagent-{session_id}"
        return self.sessions_dir / session_id / OUTPUTS_DIR_NAME


def read_json_object(path: Path) -> Mapping[str, object] | None:
    """Return a JSON object at ``path``, or None when unreadable/invalid."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def write_json(
    path: Path,
    payload: Mapping[str, object],
    *,
    mode: WriteMode = "replace",
    drop_keys: Sequence[str] = (),
    max_bytes: int | None = None,
) -> None:
    """Write one JSON document atomically (``0600`` file, ``0700`` dir).

    ``mode`` controls how the on-disk document is combined with ``payload``:

    - ``replace``: write ``payload`` as the whole document.
    - ``merge``: merge ``payload`` into the existing JSON object, preserving
      unknown top-level keys; an unreadable existing file is treated as empty.
    - ``create``: write only when the file does not exist yet.

    ``drop_keys`` removes those top-level keys after combining.
    """
    if mode not in ("replace", "merge", "create"):
        raise ValueError(f"unknown persistence write mode: {mode!r}")
    if not isinstance(payload, Mapping):
        raise TypeError("persistence payload must be a mapping")

    if mode == "create" and path.exists():
        return

    if mode == "merge":
        existing = read_json_object(path)
        document: dict[str, object] = dict(existing) if existing is not None else {}
        document.update(payload)
    else:
        document = dict(payload)
    for key in drop_keys:
        document.pop(key, None)

    try:
        data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise type(exc)(f"could not serialize {path.name}: {exc}") from exc

    if max_bytes is not None and len(data) > max_bytes:
        raise ValueError(f"{path.name} exceeds the {max_bytes}-byte limit")
    _atomic_write_bytes(path, data)


def write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int = 0o644,
    dir_mode: int = 0o755,
) -> None:
    """Atomically write a UTF-8 text file through the shared atomic outlet."""
    try:
        data = text.encode(encoding)
    except UnicodeError as exc:
        raise ValueError(f"could not encode {path.name}: {exc}") from exc
    _atomic_write_bytes(path, data, mode=mode, dir_mode=dir_mode)


def _atomic_write_bytes(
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
