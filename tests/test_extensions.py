"""Tests for Hooks, Memory, Skills, and MCP specs."""

from __future__ import annotations

from pathlib import Path

import pytest

from on_core import Engine, events, views
from on_core._internal.actions.mcp import parse_mcp_server_spec
from on_core._internal.loop.tool_dispatch import call_tool_function


async def test_hooks_veto_prepend_error_isolation_and_removal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    order: list[str] = []

    async with Engine() as engine:
        def first(event: events.HookEvent) -> str | None:
            order.append("first")
            if isinstance(event, events.PreToolUseHookEvent):
                return "blocked by policy"
            return None

        def second(_event: events.HookEvent) -> None:
            order.append("second")

        def exploding(_event: events.HookEvent) -> None:
            raise RuntimeError("hook boom")

        engine.add_hook("pre_tool_use", second)
        engine.add_hook("pre_tool_use", first, prepend=True)
        engine.add_hook("session_start", exploding)

        session = engine.create_session(ws)
        await session.start()
        assert any("hook boom" in err for err in engine.hook_errors())

        reason = await session._session_orchestrator._env.hooks.emit(
            events.PreToolUseHookEvent(session.session_id, "read", {"path": ".env"}, "c1")
        )
        assert reason == "blocked by policy"
        assert order == ["first"]  # first veto short-circuits

        engine.remove_hook("pre_tool_use", first)
        engine.remove_hook("pre_tool_use")
        reason_after = await session._session_orchestrator._env.hooks.emit(
            events.PreToolUseHookEvent(session.session_id, "read", {"path": ".env"}, "c2")
        )
        assert reason_after is None
        await session.close()


async def test_memory_crud_dedup_project_isolation_and_subscribe(tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    ws.mkdir()
    events_seen: list[views.SettingsDomain] = []

    async with Engine() as engine:
        unsub = engine.subscribe(events_seen.append)
        created = engine.save_memory(
            views.MemoryInput(content="Use pytest fixtures", scope="user", kind="preference")
        )
        assert created.content == "Use pytest fixtures"
        assert "memories" in events_seen

        with pytest.raises(ValueError, match="already exists"):
            engine.save_memory(views.MemoryInput(content="use pytest fixtures", scope="user"))

        updated = engine.save_memory(views.MemoryUpdateInput(pinned=True), memory_id=created.id)
        assert updated.pinned is True
        assert updated.content == "Use pytest fixtures"

        proj = engine.save_memory(
            views.MemoryInput(content="Local build tip", scope="project", project=str(ws))
        )
        assert proj.scope == "project"
        assert (ws / ".on-harness" / "memories" / f"{proj.id}.json").is_file()
        assert (Path(engine.config_dir) / "memories" / f"{created.id}.json").is_file()
        assert not (Path(engine.config_dir) / "memories" / f"{proj.id}.json").exists()
        engine.delete_memory(created.id)
        assert engine.memories() == ()
        assert [m.id for m in engine.memories(workspace=ws)] == [proj.id]
        proj_updated = engine.save_memory(
            views.MemoryUpdateInput(pinned=True),
            memory_id=proj.id,
            workspace=ws,
        )
        assert proj_updated.pinned is True
        engine.delete_memory(proj.id, workspace=ws)
        assert engine.memories(workspace=ws) == ()
        unsub()


async def test_skills_project_override_and_custom_data_dir(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine() as local:
        local.save_skill(
            views.SkillInput(name="demo", description="User demo", body="User body", scope="user")
        )
        local.save_skill(
            views.SkillInput(
                name="demo",
                description="Project demo",
                body="Project body",
                scope="project",
            ),
            workspace=ws,
        )
        entries = local.skills(workspace=ws)
        assert [(e.name, e.scope) for e in entries] == [("demo", "project")]

        session = local.create_session(ws)
        runtime = session._session_orchestrator
        loaded = await call_tool_function(
            runtime.tools,
            "skill",
            {"name": "demo"},
            view=runtime.tool_view(),
            call_id="s1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Project body" in loaded
        await session.close()

    other_data = tmp_path / "other-data"
    async with Engine(other_data) as other:
        # Project skills still work; a separate data dir has its own user skills.
        assert [(e.name, e.scope) for e in other.skills(workspace=ws)] == [("demo", "project")]
        other.save_skill(views.SkillInput(name="x", description="d", body="b", scope="user"))
        assert {(e.name, e.scope) for e in other.skills(workspace=ws)} == {
            ("demo", "project"),
            ("x", "user"),
        }


def test_mcp_server_spec_validation() -> None:
    cfg = parse_mcp_server_spec(
        {
            "name": "fs",
            "transport": "stdio",
            "command": "node",
            "args": ["server.js"],
            "env": {"DEBUG": "1"},
            "enabled": True,
        }
    )
    assert cfg.name == "fs"
    assert cfg.args == ("server.js",)
    assert cfg.env == (("DEBUG", "1"),)

    default_off = parse_mcp_server_spec({"name": "off", "transport": "stdio", "command": "echo"})
    assert default_off.enabled is False

    with pytest.raises(ValueError, match="unknown MCP server field"):
        parse_mcp_server_spec({"name": "bad", "transport": "stdio", "bogus": 1})
    with pytest.raises(ValueError, match="unknown MCP transport"):
        parse_mcp_server_spec({"name": "bad", "transport": "grpc"})


async def test_mcp_meta_tools_dispatch_and_permission_matrix(tmp_path: Path) -> None:
    from on_core._internal.actions.tools.controlled.mcp_list import MCP_LIST_TOOL
    from on_core._internal.actions.tools.uncontrolled.mcp_call import MCP_CALL_TOOL
    from on_core._internal.guards.permissions import decide_permission
    from on_core._internal.state.types import ApprovalMode, ToolPermission

    ws = tmp_path / "ws"
    ws.mkdir()

    # Permissions matrix: mcp_list is read (always allowed); mcp_call runs
    # automatically for enabled servers in confirm/trust and is denied in plan.
    call_args = {"server": "srv", "tool": "ping"}
    assert (
        decide_permission(MCP_LIST_TOOL, {}, workspace=ws, mode=ApprovalMode.PLAN).result
        is ToolPermission.ALLOW
    )
    assert (
        decide_permission(MCP_CALL_TOOL, call_args, workspace=ws, mode=ApprovalMode.PLAN).result
        is ToolPermission.DENY
    )
    assert (
        decide_permission(MCP_LIST_TOOL, {}, workspace=ws, mode=ApprovalMode.CONFIRM).result
        is ToolPermission.ALLOW
    )
    assert (
        decide_permission(MCP_CALL_TOOL, call_args, workspace=ws, mode=ApprovalMode.CONFIRM).result
        is ToolPermission.ALLOW
    )
    assert (
        decide_permission(MCP_CALL_TOOL, call_args, workspace=ws, mode=ApprovalMode.TRUST).result
        is ToolPermission.ALLOW
    )

    class FakeMcp:
        def list_tools(self, *, server=None, tool=None, query=None) -> str:
            return "srv / ping — check health"

        async def call_tool(self, server: str, tool: str, arguments: dict[str, object]) -> str:
            return f"{server}.{tool}({arguments})"

    async with Engine() as engine:
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        view = runtime.tool_view()
        view_with_mcp = type(view)(
            **{
                **{k: getattr(view, k) for k in view.__dataclass_fields__},
                "mcp_manager": FakeMcp(),
            }
        )
        listed = await call_tool_function(
            runtime.tools,
            "mcp_list",
            {},
            view=view_with_mcp,
            call_id="m1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "ping" in listed
        called = await call_tool_function(
            runtime.tools,
            "mcp_call",
            {"server": "srv", "tool": "ping", "arguments": {"x": 1}},
            view=view_with_mcp,
            call_id="m2",
            outputs_dir=runtime.outputs_dir,
        )
        assert called == "srv.ping({'x': 1})"
        await session.close()
