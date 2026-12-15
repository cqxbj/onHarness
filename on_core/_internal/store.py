"""Atomic per-session JSON file and index storage."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from .atomic_io import atomic_write_bytes
from .session.archive import is_valid_session_id

STORE_VERSION = 1
INDEX_NAME = "index.json"
RECORD_NAME = "session.json"
OUTPUTS_DIR_NAME = "outputs"
MAX_RECORD_BYTES = 128 * 1024 * 1024


class SessionStoreError(RuntimeError):
    """A record or index could not be written or deleted."""


class SessionStore:
    """Atomic JSON record and index I/O on disk."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser()

    @property
    def index_path(self) -> Path:
        return self.root / INDEX_NAME

    def session_dir(self, session_id: str) -> Path:
        return self.root / session_id

    def record_path(self, session_id: str) -> Path:
        return self.session_dir(session_id) / RECORD_NAME

    def legacy_record_path(self, session_id: str) -> Path:
        return self.root / f"{session_id}.json"

    def outputs_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / OUTPUTS_DIR_NAME

    def read_index(
        self, warnings: list[str]
    ) -> tuple[str, ...]:
        path = self.index_path
        if not path.exists():
            return ()
        data = _read_json_object(path, "index", warnings)
        if data is None:
            return ()

        raw_order = data.get("order", [])
        if not isinstance(raw_order, list) or not all(
            isinstance(item, str) for item in raw_order
        ):
            warnings.append("Skipped index: order is invalid")
            return ()
        return tuple(dict.fromkeys(raw_order))

    def read_record(
        self, session_id: str, warnings: list[str]
    ) -> tuple[Path, Mapping[str, object], dict[str, object]] | None:
        if not is_valid_session_id(session_id):
            warnings.append(
                f"Skipped session {session_id!r}: unsafe session id"
            )
            return None
        path = self.record_path(session_id)
        if not path.exists():
            legacy = self.legacy_record_path(session_id)
            if legacy.exists():
                path = legacy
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

    def write_record(
        self,
        session_id: str,
        workspace: Path,
        archive: Mapping[str, object],
        metadata: Mapping[str, object],
    ) -> None:
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id: {session_id!r}")
        if not isinstance(workspace, Path):
            raise SessionStoreError("workspace must be a Path")
        if not isinstance(metadata, Mapping):
            raise SessionStoreError("metadata must be a mapping")
        payload = {
            "version": STORE_VERSION,
            "session_id": session_id,
            "workspace": str(workspace),
            "updated_at": time.time(),
            "archive": archive,
            "extra": dict(metadata),
        }
        self._write_json(self.record_path(session_id), payload)
        # Clean up any legacy flat ``<session_id>.json`` once the directory
        # record is safely on disk so upgrades do not leave stale duplicates.
        try:
            self.legacy_record_path(session_id).unlink(missing_ok=True)
        except OSError:
            pass

    def write_index(self, order: Sequence[str]) -> None:
        unique_order = list(dict.fromkeys(order))
        for session_id in unique_order:
            if not is_valid_session_id(session_id):
                raise SessionStoreError(
                    f"invalid session id in index: {session_id!r}"
                )
        payload = {
            "version": STORE_VERSION,
            "order": unique_order,
        }
        self._write_json(self.index_path, payload)

    def save(
        self,
        session_id: str,
        workspace: Path,
        archive: Mapping[str, object],
        metadata: Mapping[str, object] | None = None,
    ) -> None:
        """Write record first, then append to index if not yet tracked."""
        self.write_record(
            session_id, workspace, archive, {} if metadata is None else metadata
        )
        order = self.read_index([])
        if session_id not in order:
            self.write_index((*order, session_id))

    def remove(self, session_id: str) -> None:
        """Remove from index first, then delete the record file."""
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id: {session_id!r}")
        order = self.read_index([])
        if session_id in order:
            self.write_index(tuple(sid for sid in order if sid != session_id))
        self.delete(session_id)

    def delete(self, session_id: str) -> None:
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id: {session_id!r}")
        try:
            session_dir = self.session_dir(session_id)
            if session_dir.exists():
                shutil.rmtree(session_dir)
            self.legacy_record_path(session_id).unlink(missing_ok=True)
        except OSError as exc:
            raise SessionStoreError(
                f"could not delete session {session_id}: {exc}"
            ) from exc

    def _write_json(self, path: Path, payload: Mapping[str, object]) -> None:
        try:
            data = (
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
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
            atomic_write_bytes(path, data)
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
