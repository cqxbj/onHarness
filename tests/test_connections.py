"""Tests for Engine connection CRUD, per-connection defaults, and Session overrides."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.loop.session_models import new_session_archive
from on_core._internal.primitives import persistence as _persistence


async def test_connection_crud_duplicate_rejection_and_blank_key_preservation() -> None:
    async with Engine.local() as engine:
        presets = engine.provider_presets()
        assert {p.provider for p in presets} >= {"openai", "deepseek", "custom"}

        engine.save_connection(
            views.ConnectionInput(
                name="primary",
                provider="openai",
                api_key="sk-secret-1",
                default_model="gpt-4o-mini",
            )
        )
        conns = engine.connections()
        assert len(conns) == 1
        assert conns[0].is_default is True
        assert conns[0].has_api_key is True
        assert conns[0].default_model == "gpt-4o-mini"
        assert not hasattr(conns[0], "api_key")  # secrets never leak into list views

        # set_connection_default_model updates model and context window cleanly.
        engine.set_connection_default_model("primary", "gpt-5", context_window=1_048_576)
        assert engine.connections()[0].default_model == "gpt-5"
        assert engine.connections()[0].default_context_window == 1_048_576

        # Duplicate name raises instead of silently overwriting.
        with pytest.raises(ValueError, match="already exists"):
            engine.save_connection(views.ConnectionInput(name="primary", api_key="sk-2"))

        # Editing with blank api_key preserves the stored secret and supports renaming.
        engine.save_connection(
            views.ConnectionInput(
                name="renamed",
                provider="openai",
                api_key="",
                default_model="gpt-4.1-mini",
            ),
            existing_name="primary",
        )
        assert [c.name for c in engine.connections()] == ["renamed"]
        assert engine.connections()[0].has_api_key is True
        assert engine.connections()[0].default_model == "gpt-4.1-mini"
        assert "sk-secret-1" in _persistence.config_path().read_text(encoding="utf-8")

        # Unknown connection operations fail clearly.
        with pytest.raises(ValueError, match="unknown connection"):
            engine.set_default_connection("missing")
        with pytest.raises(ValueError, match="unknown connection"):
            engine.delete_connection("missing")

        # Adding a second connection with set_default promotes it; deleting falls back cleanly.
        engine.save_connection(
            views.ConnectionInput(
                name="backup",
                provider="deepseek",
                api_key="sk-backup",
                default_model="deepseek-chat",
            ),
            set_default=True,
        )
        assert engine.config.default_connection == "backup"
        engine.delete_connection("backup")
        assert engine.config.default_connection == "renamed"


async def test_session_connection_and_model_decoupling_busy_deferral_and_subagents(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine.local() as engine:
        engine.save_connection(
            views.ConnectionInput(
                name="saved",
                api_key="k-saved",
                default_model="saved-model",
            )
        )
        engine.save_connection(
            views.ConnectionInput(
                name="other-saved",
                provider="deepseek",
                api_key="k-other",
                default_model="deepseek-chat",
            )
        )

        trial = engine.create_session(
            ws,
            connection=views.ConnectionInput(
                name="ephemeral-1",
                api_key="eph-secret-1",
                default_model="eph-default",
            ),
            model="eph-model-1",
            context_window=500_000,
        )
        assert trial.snapshot().connection_name == "ephemeral-1"
        assert trial.snapshot().model == "eph-model-1"
        assert trial.context_usage().context_window == 500_000
        assert [c.name for c in engine.connections()] == ["saved", "other-saved"]

        # Switching model on the SAME endpoint via set_ephemeral_connection reuses the SDK client.
        sdk_client_before = trial._session_orchestrator.llm_client._client
        trial.set_ephemeral_connection(
            views.ConnectionInput(
                name="ephemeral-1",
                api_key="eph-secret-1",
                default_model="eph-default",
            ),
            model="eph-model-1b",
            context_window=600_000,
        )
        assert trial._session_orchestrator.llm_client._client is sdk_client_before
        assert trial.snapshot().model == "eph-model-1b"
        assert trial.context_usage().context_window == 600_000

        # Child subagents own an isolated snapshot of the active client binding.
        child = trial._session_orchestrator.spawn_child(new_session_archive(ws))
        try:
            assert child.llm_client is not trial._session_orchestrator.llm_client
            assert (
                child.llm_client.connection
                is trial._session_orchestrator.llm_client.connection
            )
            assert child.llm_client.name == "ephemeral-1"
            assert child.llm_client.model == "eph-model-1b"
            assert child.context_usage().window == 600_000
        finally:
            await child.close()
        assert trial._session_orchestrator.llm_client.configured is True

        # Persisting session never leaks ephemeral secrets.
        engine.save_session(trial, metadata={"title": "Trial"})
        session_file = _persistence.sessions_dir() / trial.session_id / "session.json"
        assert "eph-secret-1" not in session_file.read_text(encoding="utf-8")

        # Switching while busy updates snapshot immediately and rebinds after exit.
        runtime = trial._session_orchestrator
        entered = asyncio.Event()
        release = asyncio.Event()

        async def hold_op() -> None:
            with runtime._operation_scope():
                entered.set()
                await release.wait()

        holder = asyncio.create_task(hold_op())
        await entered.wait()
        try:
            trial.set_ephemeral_connection(
                views.ConnectionInput(name="ephemeral-2", api_key="eph-2"),
                model="eph-model-2",
                context_window=1_000_000,
            )
            assert trial.snapshot().connection_name == "ephemeral-2"
            assert trial.snapshot().model == "eph-model-2"
            assert runtime.llm_client.model == "eph-model-1b"
            assert trial.context_usage().context_window == 600_000
        finally:
            release.set()
            await holder
        assert runtime.llm_client.name == "ephemeral-2"
        assert runtime.llm_client.model == "eph-model-2"
        assert trial.context_usage().context_window == 1_000_000

        # Switching saved connection without model uses that connection's default model
        # and the runtime default context window (300K).
        trial.set_connection("other-saved")
        assert trial.snapshot().connection_name == "other-saved"
        assert trial.snapshot().model == "deepseek-chat"
        assert trial.context_usage().context_window == 300_000

        # reset_connection() reverts to engine default connection and its own default model.
        trial.reset_connection()
        assert trial.snapshot().connection_name == "saved"
        assert trial.snapshot().model == "saved-model"
        assert trial.context_usage().context_window == 300_000
        assert "eph-2" not in _persistence.config_path().read_text(encoding="utf-8")

        # Strict API separation between set_connection(str) and set_ephemeral_connection(spec).
        with pytest.raises(TypeError, match="set_ephemeral_connection"):
            trial.set_connection(views.ConnectionInput(name="x", api_key="k"))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            trial.set_ephemeral_connection("saved")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="unknown connection"):
            trial.set_connection("does-not-exist")
        trial.set_connection("saved", model="override-m", context_window=200_000)
        assert trial.snapshot().connection_name == "saved"
        assert trial.snapshot().model == "override-m"
        assert trial.context_usage().context_window == 200_000
        await trial.close()


async def test_child_session_isolated_from_config_changes_and_owns_client(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine.local() as engine:
        engine.save_connection(
            views.ConnectionInput(name="a", api_key="k-a", default_model="ma")
        )
        engine.save_connection(
            views.ConnectionInput(name="b", api_key="k-b", default_model="mb")
        )
        engine.set_default_connection("b")

        session = engine.create_session(ws)
        session.set_connection("a")
        runtime = session._session_orchestrator
        child = runtime.spawn_child(new_session_archive(ws))
        try:
            assert runtime.llm_client.name == "a"
            assert runtime.llm_client.model == "ma"
            assert child.llm_client is not runtime.llm_client
            assert child.llm_client.connection is runtime.llm_client.connection
            assert child.llm_client.name == "a"
            assert child.llm_client.model == "ma"

            # An unrelated runtime setting change must not rebind either client.
            engine.update_runtime_config(compact_at_percent=55)
            assert runtime.llm_client.name == "a"
            assert runtime.llm_client.model == "ma"
            assert runtime.llm_client.configured is True
            assert session.snapshot().connection_name == "a"
            assert session.snapshot().model == "ma"
            assert child.llm_client.name == "a"
            assert child.llm_client.model == "ma"

            # Connection edits/defaults never leak into the parent or child clients.
            engine.save_connection(
                views.ConnectionInput(name="c", api_key="k-c", default_model="mc")
            )
            engine.set_default_connection("b")
            assert runtime.llm_client.name == "a"
            assert runtime.llm_client.model == "ma"
            assert child.llm_client.name == "a"
            assert child.llm_client.model == "ma"

            # Deleting the parent's pinned connection falls back only the parent;
            # the child keeps its spawn-time snapshot until it closes.
            engine.delete_connection("a")
            assert runtime.llm_client.name == "b"
            assert runtime.llm_client.model == "mb"
            assert session.snapshot().connection_name == "b"
            assert child.llm_client.name == "a"
            assert child.llm_client.model == "ma"
            assert child.llm_client.configured is True
        finally:
            await child.close()
        # Closing the child closes only its own client.
        assert runtime.llm_client.configured is True
        assert runtime.llm_client.name == "b"
        await session.close()


async def test_child_session_does_not_disable_ephemeral_parent_on_config_change(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine.local() as engine:
        session = engine.create_session(
            ws,
            connection=views.ConnectionInput(
                name="ephemeral-1",
                api_key="eph-secret",
                default_model="ephemeral-model",
            ),
            model="override-model",
        )
        runtime = session._session_orchestrator
        child = runtime.spawn_child(new_session_archive(ws))
        try:
            assert runtime.llm_client.name == "ephemeral-1"
            assert runtime.llm_client.model == "override-model"
            assert child.llm_client is not runtime.llm_client
            assert child.llm_client.name == "ephemeral-1"
            assert child.llm_client.model == "override-model"

            engine.update_runtime_config(compact_at_percent=60)
            assert runtime.llm_client.name == "ephemeral-1"
            assert runtime.llm_client.model == "override-model"
            assert runtime.model_configured is True
            assert session.snapshot().connection_name == "ephemeral-1"
            assert session.snapshot().model == "override-model"
            assert child.llm_client.name == "ephemeral-1"
            assert child.llm_client.model == "override-model"
        finally:
            await child.close()
        assert runtime.model_configured is True
        await session.close()


async def test_session_persists_own_model_and_context_and_falls_back_on_delete(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine.local() as engine:
        engine.save_connection(
            views.ConnectionInput(name="conn-a", api_key="k-a", default_model="model-a")
        )
        engine.save_connection(
            views.ConnectionInput(
                name="conn-b",
                api_key="k-b",
                default_model="model-b",
                default_context_window=500_000,
            )
        )
        sess_a = engine.create_session(ws)
        sess_b = engine.create_session(ws)

        sess_a.set_connection("conn-a", model="model-a-custom", context_window=128_000)
        sess_b.set_connection("conn-b", model="model-b-custom", context_window=200_000)
        engine.set_connection_default_model("conn-b", "model-b-new", context_window=400_000)
        engine.set_default_connection("conn-b")

        # Existing sessions A and B are completely unaffected by changing defaults.
        assert sess_a.snapshot().connection_name == "conn-a"
        assert sess_a.snapshot().model == "model-a-custom"
        assert sess_a.context_usage().context_window == 128_000
        assert sess_b.snapshot().model == "model-b-custom"
        assert sess_b.context_usage().context_window == 200_000

        engine.save_session(sess_a, metadata={"title": "A"})
        engine.save_session(sess_b, metadata={"title": "B"})
        await sess_a.close()
        await sess_b.close()

    # After restart, each session restores its own saved connection/model/context.
    async with Engine.local() as engine:
        result = engine.restore_sessions()
        sessions = [item.session for item in result.sessions]
        assert len(sessions) == 2
        snap_a, snap_b = sorted(sessions, key=lambda s: s.snapshot().connection_name)
        assert snap_a.snapshot().connection_name == "conn-a"
        assert snap_a.snapshot().model == "model-a-custom"
        assert snap_a.context_usage().context_window == 128_000
        assert snap_b.snapshot().connection_name == "conn-b"
        assert snap_b.snapshot().model == "model-b-custom"
        assert snap_b.context_usage().context_window == 200_000

        # Deleting conn-a cleanly falls back session A to conn-b's default model and window.
        engine.delete_connection("conn-a")
        assert snap_a.snapshot().connection_name == "conn-b"
        assert snap_a.snapshot().model == "model-b-new"
        assert snap_a.context_usage().context_window == 400_000
        engine.save_session(snap_a, metadata={"title": "A"})
        for s in sessions:
            await s.close()

    # Restoring after conn-a deletion keeps the clean fallback.
    async with Engine.local() as engine:
        result = engine.restore_sessions()
        assert all(item.session.snapshot().connection_name == "conn-b" for item in result.sessions)
        for item in result.sessions:
            await item.session.close()


async def test_switching_connection_or_model_without_window_resets_pin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ON_HARNESS_HOME", str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine.local() as engine:
        engine.save_connection(
            views.ConnectionInput(
                name="conn-a",
                provider="deepseek",
                base_url="https://api.deepseek.com",
                api_key="sk-a",
                default_model="deepseek-chat",
                default_context_window=1_000_000,
            ),
            set_default=True,
        )
        engine.save_connection(
            views.ConnectionInput(
                name="conn-b",
                provider="openai",
                base_url="https://api.openai.com/v1",
                api_key="sk-b",
                default_model="gpt-5",
                default_context_window=200_000,
            )
        )
        session = engine.create_session(ws)
        try:
            assert session.context_usage().context_window == 1_000_000

            # Same (connection, model) without context_window preserves custom pin.
            session.set_connection("conn-a", model="deepseek-chat", context_window=512_000)
            session.set_connection("conn-a", model="deepseek-chat")
            assert session.context_usage().context_window == 512_000

            # Different model on same connection without window falls back to connection default.
            session.set_connection("conn-a", model="deepseek-reasoner")
            assert session.context_usage().context_window == 1_000_000

            # Pin again, then switch connection + model without window: must NOT carry 512K.
            session.set_connection("conn-a", model="deepseek-chat", context_window=512_000)
            session.set_connection("conn-b", model="gpt-4.1")
            assert session.snapshot().connection_name == "conn-b"
            assert session.snapshot().model == "gpt-4.1"
            assert session.context_usage().context_window == 200_000
        finally:
            await session.close()


async def test_editing_connection_preserves_omitted_typed_and_dict_fields() -> None:
    async with Engine.local() as engine:
        engine.save_connection(
            views.ConnectionInput(
                name="a",
                provider="openai",
                base_url="https://example.com/v1",
                api_key="secret",
                default_model="gpt-x",
                default_context_window=999_000,
            )
        )

        def snapshot(name: str = "a") -> views.ConnectionOutput:
            return next(c for c in engine.connections() if c.name == name)

        # Typed spec edit supplying only identity and blank key preserves everything.
        engine.save_connection(
            views.ConnectionInput(name="a", api_key=""), existing_name="a"
        )
        conn = snapshot()
        assert conn.provider == "openai"
        assert conn.base_url == "https://example.com/v1"
        assert conn.default_model == "gpt-x"
        assert conn.default_context_window == 999_000
        assert conn.has_api_key is True
        assert "secret" in _persistence.config_path().read_text(encoding="utf-8")

        # Dict partial edit omitting provider/base_url also preserves stored values.
        engine.save_connection({"name": "a", "api_key": ""}, existing_name="a")
        conn = snapshot()
        assert conn.provider == "openai"
        assert conn.base_url == "https://example.com/v1"
        assert conn.default_model == "gpt-x"
        assert conn.default_context_window == 999_000

        # Typed rename preserves fields while replacing an explicit new key.
        engine.save_connection(
            views.ConnectionInput(name="b", api_key="secret-2"), existing_name="a"
        )
        conn = snapshot("b")
        assert conn.provider == "openai"
        assert conn.base_url == "https://example.com/v1"
        assert conn.default_model == "gpt-x"
        assert conn.default_context_window == 999_000
        assert [c.name for c in engine.connections()] == ["b"]
        text = _persistence.config_path().read_text(encoding="utf-8")
        assert "secret-2" in text and '"secret"' not in text

        # Explicit typed values update and empty strings clear editable fields.
        engine.save_connection(
            views.ConnectionInput(
                name="b",
                provider="custom",
                base_url="https://custom.example/v1",
                default_model="model-2",
                default_context_window=111_000,
            ),
            existing_name="b",
        )
        conn = snapshot("b")
        assert conn.provider == "custom"
        assert conn.base_url == "https://custom.example/v1"
        assert conn.default_model == "model-2"
        assert conn.default_context_window == 111_000

        engine.save_connection(
            views.ConnectionInput(name="b", base_url="", default_model=""),
            existing_name="b",
        )
        conn = snapshot("b")
        assert conn.base_url == ""
        assert conn.default_model == ""
        assert conn.default_context_window == 111_000

        # Creation defaults match the plain-dict path.
        engine.save_connection(views.ConnectionInput(name="fresh", api_key="k"))
        engine.save_connection({"name": "fresh-dict", "api_key": "k"})
        for name in ("fresh", "fresh-dict"):
            created = snapshot(name)
            assert created.provider == "openai"
            assert created.base_url == ""
            assert created.default_model == ""
            assert created.default_context_window == 300_000

        # Edit still requires a name.
        with pytest.raises(ValueError, match="connection name is required"):
            engine.save_connection({"api_key": "k"}, existing_name="fresh")
