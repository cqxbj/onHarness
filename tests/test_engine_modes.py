"""Tests for Engine.local, Engine.ephemeral, lifecycle, and subscribe()."""

from __future__ import annotations

from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.primitives import persistence as _persistence


def test_engine_factory_validation() -> None:
    with pytest.raises(TypeError, match="data_dir"):
        Engine.local(123)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="views.EngineInput"):
        Engine.ephemeral({"compact_at_percent": 70})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="duplicate connection name"):
        Engine.ephemeral(
            views.EngineInput(
                connections=(
                    views.ConnectionInput(name="dup", api_key="k1"),
                    views.ConnectionInput(name="dup", api_key="k2"),
                )
            )
        )
    with pytest.raises(ValueError, match="unknown default_connection"):
        Engine.ephemeral(
            views.EngineInput(
                connections=(views.ConnectionInput(name="a", api_key="k1"),),
                default_connection="missing",
            )
        )
    with pytest.raises(ValueError, match="duplicate MCP server name"):
        Engine.ephemeral(
            views.EngineInput(
                mcp_servers=(
                    views.McpServerInput(name="s", transport="stdio", command="echo"),
                    views.McpServerInput(name="s", transport="stdio", command="cat"),
                )
            )
        )


async def test_engine_lifecycle_is_idempotent_and_terminal() -> None:
    engine = Engine.ephemeral()
    assert engine.status() == views.EngineStatusOutput(
        state="created", model_configured=False, mode="ephemeral", persisted=False
    )
    with pytest.raises(RuntimeError, match="not running"):
        engine.connections()

    assert await engine.start() == ()
    assert engine.status().state == "running"
    assert await engine.start() == ()  # idempotent

    await engine.shutdown()
    assert engine.status().state == "terminated"
    await engine.shutdown()  # idempotent

    with pytest.raises(RuntimeError, match="terminated"):
        await engine.start()
    with pytest.raises(RuntimeError, match="terminated"):
        engine.connections()


async def test_ephemeral_mode_zero_disk_footprint_and_temp_cleanup(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    user_dir = _persistence.user_dir()
    assert not user_dir.exists()

    cfg = views.EngineInput(
        connections=(
            views.ConnectionInput(
                name="tmp",
                api_key="k-tmp",
                default_model="gpt-4o-mini",
            ),
        ),
        compact_at_percent=70,
        shell_rules=views.ShellRules(deny=("rm -rf *",), confirm=()),
        mcp_servers=(
            views.McpServerInput(name="m", transport="stdio", command="echo", enabled=False),
        ),
    )
    async with Engine.ephemeral(config=cfg) as engine:
        assert engine.status().mode == "ephemeral"
        assert engine.status().persisted is False
        assert engine.status().model_configured is True
        assert engine.config_dir == ""
        assert engine.skills_dir == ""
        assert engine.mcp_config_path == ""
        assert engine.permissions_config_path == ""
        assert engine.restore_sessions() == views.RestoreSessionsOutput()

        # In-memory mutators succeed without touching disk.
        engine.update_runtime_config(compact_at_percent=90)
        assert engine.config.compact_at_percent == 90
        with pytest.raises(ValueError, match="compact_at_percent"):
            engine.update_runtime_config(compact_at_percent=91)
        engine.update_runtime_config(compact_at_percent=60)
        assert engine.config.compact_at_percent == 60
        engine.save_connection(
            views.ConnectionInput(
                name="tmp2",
                api_key="k2",
                default_model="gpt-4.1-mini",
            )
        )
        assert {c.name for c in engine.connections()} == {"tmp", "tmp2"}
        assert {c.name: c.default_model for c in engine.connections()} == {
            "tmp": "gpt-4o-mini",
            "tmp2": "gpt-4.1-mini",
        }
        engine.save_permissions(views.ShellRules(deny=("danger *",), confirm=()))
        assert engine.permissions().shell_rules.deny == ("danger *",)
        mem = engine.save_memory(views.MemoryInput(content="Only in memory"))
        assert len(engine.memories()) == 1
        engine.delete_memory(mem.id)
        await engine.delete_mcp_server("m")
        assert engine.mcp_servers() == ()

        # Persistence-only APIs raise loudly.
        session = engine.create_session(ws)
        with pytest.raises(RuntimeError, match="ephemeral"):
            engine.save_session(session)
        with pytest.raises(RuntimeError, match="ephemeral"):
            engine.delete_session(session)
        with pytest.raises(RuntimeError, match="ephemeral"):
            engine.save_skill(views.SkillInput(name="u", description="d", body="b", scope="user"))

        # Spilled output dir lives outside user_dir and is removed on close().
        outputs_dir = session._session_orchestrator.outputs_dir
        outputs_dir.mkdir(parents=True, exist_ok=True)
        (outputs_dir / "spill.txt").write_text("data", encoding="utf-8")
        await session.close()
        assert not outputs_dir.exists()

    assert not user_dir.exists()


async def test_local_mode_isolates_custom_data_dirs(tmp_path: Path) -> None:
    dir_a = tmp_path / "profile-a"
    dir_b = tmp_path / "profile-b"
    default_user_dir = _persistence.user_dir()

    async with Engine.local(dir_a) as a, Engine.local(data_dir=dir_b) as b:
        assert a.status().mode == "local"
        assert a.status().persisted is True
        assert a.config_dir == str(dir_a.resolve())
        assert b.config_dir == str(dir_b.resolve())

        a.save_connection(views.ConnectionInput(name="ca", api_key="ka"))
        b.save_connection(views.ConnectionInput(name="cb", api_key="kb"))
        a.save_memory(views.MemoryInput(content="mem-a"))
        b.save_memory(views.MemoryInput(content="mem-b"))
        assert [c.name for c in a.connections()] == ["ca"]
        assert [c.name for c in b.connections()] == ["cb"]
        assert [m.content for m in a.memories()] == ["mem-a"]
        assert [m.content for m in b.memories()] == ["mem-b"]

    assert not default_user_dir.exists()
    async with Engine.local(dir_a) as reopened:
        assert [c.name for c in reopened.connections()] == ["ca"]
        assert [m.content for m in reopened.memories()] == ["mem-a"]


async def test_subscribe_emits_typed_domains_and_isolates_errors() -> None:
    seen: list[views.SettingsDomain] = []

    def boom(_domain: views.SettingsDomain) -> None:
        raise RuntimeError("broken UI subscriber")

    async with Engine.ephemeral() as engine:
        with pytest.raises(TypeError):
            engine.subscribe("not-callable")  # type: ignore[arg-type]
        unsub_boom = engine.subscribe(boom)
        unsub_seen = engine.subscribe(seen.append)

        engine.update_runtime_config(compact_at_percent=65)
        engine.save_connection(views.ConnectionInput(name="c1", api_key="k1"))
        engine.save_permissions(views.ShellRules(deny=("bad *",), confirm=()))
        mem = engine.save_memory(views.MemoryInput(content="note"))
        engine.delete_memory(mem.id)
        await engine.save_mcp_server(
            views.McpServerInput(name="srv", transport="stdio", command="echo", enabled=False)
        )

        unsub_seen()
        unsub_seen()  # idempotent
        unsub_boom()
        engine.update_runtime_config(compact_at_percent=75)

    assert seen == ["config", "connections", "permissions", "memories", "memories", "mcp"]
