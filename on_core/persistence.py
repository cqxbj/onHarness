"""Session persistence: save and restore primary sessions via atomic JSON files."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import uuid4

from ._internal.session.archive import is_valid_session_id
from .config import CoreConfig
from .session import Session, restore_session

__all__ = [
    "JsonSessionStore",
    "SessionStoreError",
    "is_valid_session_id",
]

STORE_VERSION = 1
INDEX_NAME = "index.json"
MAX_RECORD_BYTES = 128 * 1024 * 1024


class SessionStoreError(RuntimeError):
    """A record or index could not be written or deleted."""


class JsonSessionStore:
    """Manage reading, writing, restoring, and deleting sessions on disk."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser()

    @property
    def index_path(self) -> Path:
        return self.root / INDEX_NAME

    def record_path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.json"

    def load_all(
        self,
        core_config: CoreConfig,
        fallback_workspace: Path | None = None,
    ) -> tuple[list[tuple[Session, dict[str, object]]], str | None, list[str]]:
        """Load and restore saved sessions: ``([(session, extra)], active_id, warnings)``.

        Missing or malformed files are skipped with warnings and left untouched.
        """
        warnings: list[str] = []
        order, active_id = self._read_index(warnings)
        sessions: list[tuple[Session, dict[str, object]]] = []

        for session_id in order:
            loaded = self._read_record(session_id, warnings)
            if loaded is None:
                continue
            workspace, archive, extra = loaded

            if not workspace.is_dir() and fallback_workspace is not None:
                warnings.append(
                    f"Workspace for saved session {session_id} is "
                    f"missing ({workspace}); using {fallback_workspace}."
                )
                workspace = fallback_workspace

            try:
                session = restore_session(
                    core_config, archive, workspace=workspace
                )
            except Exception as exc:  # noqa: BLE001 - skip one bad archive
                warnings.append(
                    f"Could not restore session {session_id}: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            sessions.append((session, extra))

        return sessions, active_id, warnings

    def save(
        self,
        session: Session,
        extra: Mapping[str, object] | None = None,
    ) -> None:
        """Export and atomically write one primary session."""
        session_id = session.session_id
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id: {session_id!r}")
        workspace = session.snapshot().workspace
        if not isinstance(workspace, Path):
            raise SessionStoreError("workspace must be a Path")
        extra_map = {} if extra is None else extra
        if not isinstance(extra_map, Mapping):
            raise SessionStoreError("extra must be a mapping")

        payload = {
            "version": STORE_VERSION,
            "session_id": session_id,
            "workspace": str(workspace),
            "updated_at": time.time(),
            "archive": session.export_archive(),
            "extra": dict(extra_map),
        }
        self._write_json(self.record_path(session_id), payload)

    def save_index(
        self,
        order: Sequence[str],
        active_id: str | None = None,
    ) -> None:
        """Atomically write session order and active session ID."""
        unique_order = list(dict.fromkeys(order))
        for session_id in unique_order:
            if not is_valid_session_id(session_id):
                raise SessionStoreError(
                    f"invalid session id in index: {session_id!r}"
                )
        active = active_id if active_id in unique_order else None
        payload = {
            "version": STORE_VERSION,
            "order": unique_order,
            "active_id": active,
        }
        self._write_json(self.index_path, payload)

    def delete(self, session_id: str) -> None:
        """Delete one record; missing files are ignored."""
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id: {session_id!r}")
        try:
            self.record_path(session_id).unlink(missing_ok=True)
        except OSError as exc:
            raise SessionStoreError(
                f"could not delete session {session_id}: {exc}"
            ) from exc

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _read_index(
        self, warnings: list[str]
    ) -> tuple[tuple[str, ...], str | None]:
        path = self.index_path
        if not path.exists():
            return (), None
        data = _read_json_object(path, "index", warnings)
        if data is None:
            return (), None

        raw_order = data.get("order", [])
        if not isinstance(raw_order, list) or not all(
            isinstance(item, str) for item in raw_order
        ):
            warnings.append("Skipped index: order is invalid")
            return (), None
        order = tuple(dict.fromkeys(raw_order))
        raw_active = data.get("active_id")
        active_id = (
            raw_active
            if isinstance(raw_active, str) and raw_active in order
            else None
        )
        return order, active_id

    def _read_record(
        self, session_id: str, warnings: list[str]
    ) -> tuple[Path, Mapping[str, object], dict[str, object]] | None:
        if not is_valid_session_id(session_id):
            warnings.append(
                f"Skipped session {session_id!r}: unsafe session id"
            )
            return None
        path = self.record_path(session_id)
        try:
            if path.stat().st_size > MAX_RECORD_BYTES:
                warnings.append(
                    f"Skipped session {session_id}: exceeds size limit"
                )
                return None
        except OSError as exc:
            warnings.append(
                f"Skipped session {session_id}: unreadable ({exc})"
            )
            return None

        data = _read_json_object(path, f"session {session_id}", warnings)
        if data is None:
            return None
        if data.get("session_id") != session_id:
            warnings.append(
                f"Skipped session {session_id}: id does not match file"
            )
            return None

        workspace = data.get("workspace")
        archive = data.get("archive")
        extra = data.get("extra", {})
        if (
            not isinstance(workspace, str)
            or not workspace.strip()
            or not isinstance(archive, Mapping)
            or not isinstance(extra, Mapping)
        ):
            warnings.append(
                f"Skipped session {session_id}: record fields are invalid"
            )
            return None

        return Path(workspace).expanduser(), archive, dict(extra)

    def _write_json(self, path: Path, payload: Mapping[str, object]) -> None:
        try:
            data = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise SessionStoreError(
                f"could not serialize {path.name}: {exc}"
            ) from exc
        if len(data) > MAX_RECORD_BYTES:
            raise SessionStoreError(
                f"{path.name} exceeds the {MAX_RECORD_BYTES}-byte limit"
            )

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.parent.chmod(0o700)
            except OSError:
                pass
            # Write to a sibling temp file, fsync, and replace atomically.
            temp = path.with_name(
                f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp"
            )
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, path)
                try:
                    path.chmod(0o600)
                except OSError:
                    pass
            except BaseException:
                try:
                    temp.unlink()
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise SessionStoreError(
                f"could not write {path.name}: {exc}"
            ) from exc


def _read_json_object(
    path: Path, label: str, warnings: list[str]
) -> Mapping[str, object] | None:
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        warnings.append(f"Skipped {label}: unreadable ({exc})")
        return None
    if not isinstance(data, Mapping):
        warnings.append(f"Skipped {label}: not a JSON object")
        return None
    version = data.get("version")
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != STORE_VERSION
    ):
        warnings.append(f"Skipped {label}: unsupported version {version!r}")
        return None
    return data
