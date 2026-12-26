"""Tests for Engine, lifecycle, persistence, and subscribe()."""

from __future__ import annotations

from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.primitives import persistence as _persistence


def test_engine_factory_validation() -> None:
    with pytest.raises(TypeError, match="data_dir"):
        Engine(123)  # type: ignore[arg-type]


async def test_engine_lifecycle_is_idempotent_and_terminal() -> None:
    engine = Engine()
    status = engine.status()
    assert status.state == "created"
    assert status.model_configured is False
    assert isinstance(status.sandbox, views.SandboxStatusOutput)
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


async def test_local_mode_persists_settings_and_session_data(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    data_dir = tmp_path / "data"

    async with Engine(data_dir) as engine:
        assert engine.status().model_configured is False
        assert engine.config_dir == str(data_dir.resolve())
        assert engine.skills_dir == str((data_dir / "skills").resolve())
        assert engine.mcp_config_path == str((data_dir / "mcp.json").resolve())
        assert engine.permissions_config_path == str((data_dir / "permissions.json").resolve())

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
        assert {c.name for c in engine.connections()} == {"tmp2"}
        engine.save_permissions(views.ShellRules(deny=("danger *",), confirm=()))
        assert engine.permissions().shell_rules.deny == ("danger *",)
        mem = engine.save_memory(views.MemoryInput(content="Persisted memory"))
        assert len(engine.memories()) == 1
        engine.delete_memory(mem.id)
        await engine.save_mcp_server(
            views.McpServerInput(name="m", transport="stdio", command="echo", enabled=False)
        )
        await engine.delete_mcp_server("m")
        assert engine.mcp_servers() == ()

        session = engine.create_session(ws)
        await session.start()
        engine.save_session(session)
        await session.close()

    async with Engine(data_dir) as reopened:
        assert reopened.config.compact_at_percent == 60
        assert [c.name for c in reopened.connections()] == ["tmp2"]
        restored = reopened.restore_sessions()
        assert len(restored.sessions) == 1


async def test_local_mode_isolates_custom_data_dirs(tmp_path: Path) -> None:
    dir_a = tmp_path / "profile-a"
    dir_b = tmp_path / "profile-b"
    default_user_dir = _persistence.user_dir()

    async with Engine(dir_a) as a, Engine(data_dir=dir_b) as b:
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
    async with Engine(dir_a) as reopened:
        assert [c.name for c in reopened.connections()] == ["ca"]
        assert [m.content for m in reopened.memories()] == ["mem-a"]


async def test_subscribe_emits_typed_domains_and_isolates_errors() -> None:
    seen: list[views.SettingsDomain] = []

    def boom(_domain: views.SettingsDomain) -> None:
        raise RuntimeError("broken UI subscriber")

    async with Engine() as engine:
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


def test_user_dir_uses_platform_standard_paths_when_packaged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    monkeypatch.setattr(_persistence, "_is_packaged", lambda: True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

    monkeypatch.setattr(_persistence.sys, "platform", "darwin")
    monkeypatch.setattr(_persistence, "_is_windows", lambda: False)
    assert _persistence.user_dir() == fake_home / "Library" / "Application Support" / "onHarness"

    monkeypatch.setattr(_persistence.sys, "platform", "win32")
    monkeypatch.setattr(_persistence, "_is_windows", lambda: True)
    win_appdata = tmp_path / "roaming"
    monkeypatch.setenv("APPDATA", str(win_appdata))
    assert _persistence.user_dir() == win_appdata / "onHarness"
    monkeypatch.delenv("APPDATA")
    assert _persistence.user_dir() == fake_home / "AppData" / "Roaming" / "onHarness"

    monkeypatch.setattr(_persistence.sys, "platform", "linux")
    monkeypatch.setattr(_persistence, "_is_windows", lambda: False)
    xdg_data = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    assert _persistence.user_dir() == xdg_data / "on-harness"
    monkeypatch.setenv("XDG_DATA_HOME", "relative/ignored")
    assert _persistence.user_dir() == fake_home / ".local" / "share" / "on-harness"
    monkeypatch.delenv("XDG_DATA_HOME")
    assert _persistence.user_dir() == fake_home / ".local" / "share" / "on-harness"
