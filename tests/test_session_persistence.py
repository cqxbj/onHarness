"""Tests for SessionArchive, atomic session_store, TurnQueue, and close tombstones."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.loop import session_store as _store
from on_core._internal.loop.queue import TurnQueue
from on_core._internal.loop.session_models import (
    SessionArchive,
    SessionArchiveError,
    decode_archive,
    encode_archive,
)
from on_core._internal.primitives import persistence as _persistence
from on_core._internal.state.checklist import ChecklistItemInternal


def test_session_archive_round_trip_and_validation(tmp_path: Path) -> None:
    archive = SessionArchive(
        session_id="a" * 32,
        workspace=tmp_path,
        agent="confirm",
        messages=(
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ),
        usage={"last_prompt_tokens": 12, "last_completion_tokens": 3},
        checklist=(ChecklistItemInternal(content="step 1", status="in_progress"),),
    )
    encoded = encode_archive(archive)
    # Mutating encoded copy must not affect original dataclass fields.
    encoded["messages"][1]["content"] = "mutated"  # type: ignore[index]
    assert archive.messages[1]["content"] == "hi"

    restored = decode_archive(encode_archive(archive))
    assert restored.session_id == archive.session_id
    assert restored.checklist == archive.checklist
    assert restored.usage["last_prompt_tokens"] == 12

    # Legacy archives using "todos" still decode into checklist cleanly.
    legacy_payload = encode_archive(archive)
    legacy_payload["todos"] = legacy_payload.pop("checklist")
    assert decode_archive(legacy_payload).checklist == archive.checklist

    with pytest.raises(SessionArchiveError):
        decode_archive({"version": 999})


async def test_session_persistence_order_restore_dedup_and_fallback(tmp_path: Path) -> None:
    ws_a = tmp_path / "ws-a"
    ws_b = tmp_path / "ws-b"
    fallback = tmp_path / "fallback"
    ws_a.mkdir()
    ws_b.mkdir()
    fallback.mkdir()

    async with Engine() as engine:
        s1 = engine.create_session(ws_a)
        s2 = engine.create_session(ws_b)
        engine.save_session(s1, metadata={"title": "First"})
        engine.save_session(s2, metadata={"title": "Second"})
        id1, id2 = s1.session_id, s2.session_id

        # Restoring while live reuses the existing handles instead of duplicating.
        result = engine.restore_sessions()
        assert isinstance(result, views.RestoreSessionsOutput)
        assert result.warnings == ()
        assert [item.session for item in result.sessions] == [s1, s2]

    # Inject a corrupt record into the index; restore must skip it with a warning.
    sessions_root = _persistence.sessions_dir()
    bad_id = "f" * 32
    bad_path = _store.record_path(sessions_root, bad_id)
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{not valid json", encoding="utf-8")
    idx_path = _store.index_path(sessions_root)
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    idx_data["order"].append(bad_id)
    idx_path.write_text(json.dumps(idx_data), encoding="utf-8")

    # Remove ws_b so fallback_workspace is exercised.
    ws_b.rmdir()

    async with Engine() as reopened:
        result = reopened.restore_sessions(fallback_workspace=fallback)
        assert [item.session.session_id for item in result.sessions] == [id1, id2]
        assert [item.metadata["title"] for item in result.sessions] == ["First", "Second"]
        assert Path(result.sessions[1].session.snapshot().workspace) == fallback.resolve()
        assert any(bad_id in w for w in result.warnings)

        reopened.delete_session(id1)
        remaining_order = json.loads(idx_path.read_text(encoding="utf-8"))["order"]
        assert id1 not in remaining_order


async def test_turn_queue_cancelling_local_command_resolves_future() -> None:
    started = asyncio.Event()
    executed_batches: list[tuple[str, ...]] = []

    async def execute_batch(batch, _is_cmd) -> None:
        executed_batches.append(tuple(x.text for x in batch))
        for item in batch:
            item.completion.set_result("ok")

    async def slow_local_command(_text: str) -> bool:
        started.set()
        await asyncio.sleep(10)
        return True

    queue = TurnQueue(
        execute_batch=execute_batch,
        is_closed=lambda: False,
        is_busy=lambda: False,
        local_command=lambda: slow_local_command,
        notice=lambda _text: None,
    )
    fut = queue.enqueue("/slow-ui")
    await started.wait()
    await queue.close()
    assert fut.cancelled()
    assert executed_batches == []


async def test_closed_session_becomes_inert_tombstone(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        await session.start()
        await session.close()
        await session.close()  # idempotent

        assert session.status().state == "closed"
        with pytest.raises(RuntimeError, match="closed"):
            session.submit("hello")
        with pytest.raises(RuntimeError, match="closed"):
            session.set_reasoning_effort("high")
        with pytest.raises(RuntimeError, match="closed"):
            session.switch_agent("trust")
