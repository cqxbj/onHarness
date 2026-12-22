"""Atomic per-session JSON file and index storage.

Module functions take the sessions ``root`` directory explicitly; there is no
in-memory store object.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..primitives.persistence import write_json
from .session_models import is_valid_session_id

STORE_VERSION = 1
INDEX_NAME = "index.json"
RECORD_NAME = "session.json"
MAX_RECORD_BYTES = 128 * 1024 * 1024


class SessionStoreError(RuntimeError):
    """A record or index could not be written or deleted."""


def _root_dir(root: Path) -> Path:
    return Path(root).expanduser()


def index_path(root: Path) -> Path:
    return _root_dir(root) / INDEX_NAME


def session_dir(root: Path, session_id: str) -> Path:
    return _root_dir(root) / session_id


def record_path(root: Path, session_id: str) -> Path:
    return session_dir(root, session_id) / RECORD_NAME


def legacy_record_path(root: Path, session_id: str) -> Path:
    return _root_dir(root) / f"{session_id}.json"


def read_index(root: Path, warnings: list[str]) -> tuple[str, ...]:
    path = index_path(root)
    if not path.exists():
        return ()
    data = _read_json_object(path, "index", warnings)
    if data is None:
        return ()

    raw_order = data.get("order", [])
    if not isinstance(raw_order, list) or not all(isinstance(item, str) for item in raw_order):
        warnings.append("Skipped index: order is invalid")
        return ()
    return tuple(dict.fromkeys(raw_order))


def read_record(
    root: Path, session_id: str, warnings: list[str]
) -> tuple[Path, Mapping[str, object], dict[str, object]] | None:
    if not is_valid_session_id(session_id):
        warnings.append(f"Skipped session {session_id!r}: unsafe session id")
        return None
    path = record_path(root, session_id)
    if not path.exists():
        legacy = legacy_record_path(root, session_id)
        if legacy.exists():
            path = legacy
    try:
        if path.stat().st_size > MAX_RECORD_BYTES:
            warnings.append(f"Skipped session {session_id}: exceeds size limit")
            return None
    except OSError as exc:
        warnings.append(f"Skipped session {session_id}: unreadable ({exc})")
        return None

    data = _read_json_object(path, f"session {session_id}", warnings)
    if data is None:
        return None
    if data.get("session_id") != session_id:
        warnings.append(f"Skipped session {session_id}: id does not match file")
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
        warnings.append(f"Skipped session {session_id}: record fields are invalid")
        return None

    return Path(workspace).expanduser(), archive, dict(extra)


def write_record(
    root: Path,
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
    _write_json(record_path(root, session_id), payload)
    # Clean up any legacy flat ``<session_id>.json`` once the directory
    # record is safely on disk so upgrades do not leave stale duplicates.
    try:
        legacy_record_path(root, session_id).unlink(missing_ok=True)
    except OSError:
        pass


def write_index(root: Path, order: Sequence[str]) -> None:
    unique_order = list(dict.fromkeys(order))
    for session_id in unique_order:
        if not is_valid_session_id(session_id):
            raise SessionStoreError(f"invalid session id in index: {session_id!r}")
    payload = {
        "version": STORE_VERSION,
        "order": unique_order,
    }
    _write_json(index_path(root), payload)


def save(
    root: Path,
    session_id: str,
    workspace: Path,
    archive: Mapping[str, object],
    metadata: Mapping[str, object] | None = None,
) -> None:
    """Write record first, then append to index if not yet tracked."""
    write_record(
        root,
        session_id,
        workspace,
        archive,
        {} if metadata is None else metadata,
    )
    order = read_index(root, [])
    if session_id not in order:
        write_index(root, (*order, session_id))


def remove(root: Path, session_id: str) -> None:
    """Remove from index first, then delete the record file."""
    if not is_valid_session_id(session_id):
        raise SessionStoreError(f"invalid session id: {session_id!r}")
    order = read_index(root, [])
    if session_id in order:
        write_index(root, tuple(sid for sid in order if sid != session_id))
    delete(root, session_id)


def delete(root: Path, session_id: str) -> None:
    if not is_valid_session_id(session_id):
        raise SessionStoreError(f"invalid session id: {session_id!r}")
    try:
        target_dir = session_dir(root, session_id)
        if target_dir.exists():
            shutil.rmtree(target_dir)
        legacy_record_path(root, session_id).unlink(missing_ok=True)
    except OSError as exc:
        raise SessionStoreError(f"could not delete session {session_id}: {exc}") from exc


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    try:
        write_json(
            path,
            payload,
            mode="replace",
            max_bytes=MAX_RECORD_BYTES,
        )
    except (TypeError, ValueError) as exc:
        raise SessionStoreError(str(exc)) from exc
    except OSError as exc:
        raise SessionStoreError(f"could not write {path.name}: {exc}") from exc


def _read_json_object(path: Path, label: str, warnings: list[str]) -> Mapping[str, object] | None:
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        warnings.append(f"Skipped {label}: unreadable ({exc})")
        return None
    if not isinstance(data, Mapping):
        warnings.append(f"Skipped {label}: not a JSON object")
        return None
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != STORE_VERSION:
        warnings.append(f"Skipped {label}: unsupported version {version!r}")
        return None
    return data


# ---- session runtime scratch/workspace helpers ----


def clear_outputs(outputs_dir: Path) -> None:
    """Remove a session's scratch outputs directory if present."""
    shutil.rmtree(outputs_dir, ignore_errors=True)


def write_spill_text(path: Path, text: str) -> None:
    """Write oversized tool output to a private spill file (best-effort)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
