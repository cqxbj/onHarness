"""Startup restoration: decode desktop extra metadata for restored sessions."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from on_core.config import CoreConfig
from on_core.persistence import JsonSessionStore
from on_core.session import Session

from .formatting import title_from_text
from .state.transcript import Transcript, UserItem
from .state.transcript_codec import decode_transcript

__all__ = ["RestoredSession", "load_restored"]


@dataclass(frozen=True, slots=True)
class RestoredSession:
    """One session loaded from disk, before its UI bridge is bound."""

    session: Session
    transcript: Transcript
    title: str | None = None
    last_active_at: float = 0.0


def load_restored(
    store: JsonSessionStore,
    core_config: CoreConfig,
    fallback_workspace: Path,
) -> tuple[list[RestoredSession], str | None, list[str]]:
    """Restore every valid session: ``(sessions, active_id, warnings)``."""
    warnings: list[str] = []
    try:
        loaded, active_id, store_warnings = store.load_all(
            core_config, fallback_workspace=fallback_workspace
        )
    except Exception as exc:  # noqa: BLE001 - start empty on store failure
        warnings.append(
            f"Could not read saved sessions: {type(exc).__name__}: {exc}"
        )
        return [], None, warnings

    warnings.extend(store_warnings)
    restored: list[RestoredSession] = []
    for session, extra in loaded:
        try:
            transcript = decode_transcript(extra.get("transcript"))
            title_val = extra.get("title")
            if title_val is not None and not isinstance(title_val, str):
                raise ValueError("title must be a string or null")
            title = (
                title_val
                if title_val is not None
                else next(
                    (
                        title_from_text(item.text)
                        for item in transcript.items
                        if isinstance(item, UserItem)
                    ),
                    None,
                )
            )
            raw_active = extra.get("last_active_at", 0.0)
            if isinstance(raw_active, bool) or not isinstance(
                raw_active, (int, float)
            ):
                raise ValueError("last_active_at must be a number")
            last_active_at = float(raw_active)
            if not math.isfinite(last_active_at) or last_active_at < 0:
                raise ValueError("last_active_at must be finite and non-negative")
        except Exception as exc:  # noqa: BLE001 - skip bad UI state
            warnings.append(
                f"Skipped saved session {session.session_id}: {exc}"
            )
            continue

        restored.append(
            RestoredSession(
                session=session,
                transcript=transcript,
                title=title,
                last_active_at=last_active_at,
            )
        )
    return restored, active_id, warnings
