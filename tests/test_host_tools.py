"""Tests for generic host-provided tools injected through Engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import FakeLLM

from on_core import Engine, views
from on_core._internal.guards.permissions_decision import (
    build_tool_permission_request,
    decide_tool_permission,
)
from on_core._internal.loop.session_models import new_session_archive
from on_core._internal.loop.tool_dispatch import call_tool_function
from on_core._internal.state.types import ApprovalMode, ToolCapability, ToolPermission


def _schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
    }


def test_register_host_tool_validation_and_lifecycle() -> None:
    async def _run() -> None:
        engine = Engine.ephemeral()
        assert engine.status().state == "created"

        async def handler(args: dict[str, object]) -> str:
            return str(args.get("value") or "")

        with pytest.raises(ValueError, match="name"):
            engine.register_host_tool(
                "bad name", description="d", parameters=_schema(), handler=handler
            )
        with pytest.raises(ValueError, match="description"):
            engine.register_host_tool(
                "good", description=" ", parameters=_schema(), handler=handler
            )
        with pytest.raises(TypeError, match="parameters"):
            engine.register_host_tool(
                "good", description="d", parameters=[], handler=handler  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="object schema"):
            engine.register_host_tool(
                "good",
                description="d",
                parameters={"type": "array"},
                handler=handler,
            )
        with pytest.raises(ValueError, match="properties"):
            engine.register_host_tool(
                "good",
                description="d",
                parameters={"type": "object", "properties": []},
                handler=handler,
            )
        with pytest.raises(ValueError, match="JSON-serializable"):
            engine.register_host_tool(
                "good",
                description="d",
                parameters={"type": "object", "properties": {"v": {1, 2}}},
                handler=handler,
            )
        with pytest.raises(TypeError, match="handler"):
            engine.register_host_tool(
                "good", description="d", parameters=_schema(), handler="nope"  # type: ignore[arg-type]
            )
        with pytest.raises(TypeError, match="read_only"):
            engine.register_host_tool(
                "good",
                description="d",
                parameters=_schema(),
                handler=handler,
                read_only="yes",  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError, match="built-in"):
            engine.register_host_tool(
                "read", description="d", parameters=_schema(), handler=handler
            )

        engine.register_host_tool(
            "host_echo", description="Echo", parameters=_schema(), handler=handler
        )
        with pytest.raises(ValueError, match="already registered"):
            engine.register_host_tool(
                "host_echo", description="Echo", parameters=_schema(), handler=handler
            )

        await engine.start()
        await engine.shutdown()
        with pytest.raises(RuntimeError, match="terminated"):
            engine.register_host_tool(
                "after_stop", description="d", parameters=_schema(), handler=handler
            )

    import asyncio

    asyncio.run(_run())


async def test_host_tool_availability_controls_new_sessions(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    enabled = [False]

    async def handler(_args: dict[str, object]) -> str:
        return "ok"

    async with Engine.ephemeral() as engine:
        engine.register_host_tool(
            "host_available",
            description="Available sometimes",
            parameters=_schema(),
            handler=handler,
            read_only=True,
            available=lambda: enabled[0],
        )
        created_early = engine.create_session(ws)
        started_early = engine.create_session(ws)
        await started_early.start()
        assert "host_available" not in created_early._session_orchestrator.tools
        assert "host_available" not in started_early._session_orchestrator.tools

        enabled[0] = True
        new_session = engine.create_session(ws)
        assert "host_available" in new_session._session_orchestrator.tools
        assert "host_available" not in created_early._session_orchestrator.tools
        assert "host_available" not in started_early._session_orchestrator.tools

        started_live = engine.create_session(ws)
        await started_live.start()
        assert "host_available" in started_live._session_orchestrator.tools
        enabled[0] = False
        next_session = engine.create_session(ws)
        assert "host_available" not in next_session._session_orchestrator.tools
        assert "host_available" in new_session._session_orchestrator.tools
        assert "host_available" in started_live._session_orchestrator.tools
        await started_live.close()
        await started_early.close()
        await created_early.close()
        await next_session.close()
        await new_session.close()


async def test_host_tools_are_session_snapshotted_with_permission_classes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async def read_handler(_args: dict[str, object]) -> str:
        return "read"

    def action_handler(_args: dict[str, object]) -> str:
        return "action"

    async with Engine.ephemeral() as engine:
        # Registering after a started session does not alter its schema.
        before = engine.create_session(ws)
        await before.start()

        engine.register_host_tool(
            "host_read",
            description="Read host value",
            parameters=_schema(),
            handler=read_handler,
            read_only=True,
        )
        engine.register_host_tool(
            "host_action",
            description="Act on host",
            parameters=_schema(),
            handler=action_handler,
        )
        engine.register_host_tool(
            "host_child",
            description="Child host value",
            parameters=_schema(),
            handler=read_handler,
            read_only=True,
            allow_in_subagent=True,
        )

        assert "host_read" not in before._session_orchestrator.tools
        assert before.has_tool("host_read") is False
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        assert session.has_tool("host_read") is True
        assert {"host_read", "host_action", "host_child"} <= set(runtime.tools)
        assert runtime.tools["host_read"].capability is ToolCapability.HOST_READ
        assert runtime.tools["host_action"].capability is ToolCapability.HOST_ACTION
        schema_names = [schema["function"]["name"] for schema in runtime._tool_schemas]
        assert schema_names[-3:] == ["host_read", "host_action", "host_child"]

        read_req = build_tool_permission_request(runtime.tools["host_read"], {"value": "x"}, ws)
        action_req = build_tool_permission_request(
            runtime.tools["host_action"], {"value": "x"}, ws
        )
        assert read_req.capability is ToolCapability.HOST_READ
        assert (
            decide_tool_permission(read_req, approval=ApprovalMode.PLAN).result
            is ToolPermission.ALLOW
        )
        assert (
            decide_tool_permission(read_req, approval=ApprovalMode.CONFIRM).result
            is ToolPermission.ALLOW
        )
        assert (
            decide_tool_permission(read_req, approval=ApprovalMode.AUTO).result
            is ToolPermission.ALLOW
        )
        assert (
            decide_tool_permission(action_req, approval=ApprovalMode.PLAN).result
            is ToolPermission.DENY
        )
        assert (
            decide_tool_permission(action_req, approval=ApprovalMode.CONFIRM).result
            is ToolPermission.CONFIRM
        )
        assert (
            decide_tool_permission(action_req, approval=ApprovalMode.AUTO).result
            is ToolPermission.ALLOW
        )

        child = runtime.spawn_child(new_session_archive(ws))
        assert "host_child" in child.tools
        assert "host_read" not in child.tools
        assert "host_action" not in child.tools
        await child.close()
        await session.close()
        await before.close()


async def test_host_tool_runs_through_turn_pipeline_and_handles_errors(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    seen: list[dict[str, object]] = []

    async def echo(args: dict[str, object]) -> str:
        seen.append(dict(args))
        return f"echo:{args.get('value')}"

    async def bad(_args: dict[str, object]) -> object:
        return 42

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "host_echo",
                                "arguments": json.dumps({"value": "hello"}),
                            },
                        }
                    ],
                },
                {"prompt_tokens": 10, "completion_tokens": 5},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "Done."},
                {"prompt_tokens": 20, "completion_tokens": 3},
                "stop",
            ),
        ]
    )

    async with Engine.ephemeral(
        views.EngineInput(
            connections=(views.ConnectionInput(name="c", api_key="k", default_model="m"),)
        )
    ) as engine:
        engine.register_host_tool(
            "host_echo", description="Echo", parameters=_schema(), handler=echo
        )
        engine.register_host_tool(
            "host_bad", description="Bad", parameters=_schema(), handler=bad
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake
        prompts: list[str] = []

        async def allow(request: views.ConfirmRequest) -> bool:
            prompts.append(request.tool_name)
            return True

        await session.start(on_confirm=allow)
        try:
            answer = await session.submit("call echo")
            assert answer == "Done."
            assert prompts == ["host_echo"]
            assert seen == [{"value": "hello"}]
            # The second model request includes the tool result message.
            tool_messages = [
                message
                for message in fake.requests[1]
                if message.get("role") == "tool"
            ]
            assert tool_messages and "echo:hello" in str(tool_messages[-1].get("content"))

            result = await call_tool_function(
                session._session_orchestrator.tools,
                "host_bad",
                {"value": "x"},
                view=session._session_orchestrator.tool_view(),
                call_id="b1",
                outputs_dir=session._session_orchestrator.outputs_dir,
            )
            assert result.startswith("Error: TypeError:")
            assert "must return a string" in result
        finally:
            await session.close()


async def test_host_tools_apply_when_restored_after_registration(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    data_dir = tmp_path / "data"

    async def handler(_args: dict[str, object]) -> str:
        return "ok"

    async with Engine.local(data_dir) as first:
        session = first.create_session(ws)
        await session.start()
        first.save_session(session, {"title": "Saved"})
        await session.close()

    async with Engine.local(data_dir) as second:
        restored = second.restore_sessions(fallback_workspace=ws)
        assert restored.warnings == ()
        assert len(restored.sessions) == 1
        restored_session = restored.sessions[0].session
        # Restored sessions are still in ``created``: registering afterwards
        # refreshes their toolset; started sessions keep their snapshot.
        second.register_host_tool(
            "host_restore",
            description="Restored host tool",
            parameters=_schema(),
            handler=handler,
            read_only=True,
        )
        assert "host_restore" in restored_session._session_orchestrator.tools
        assert restored_session.has_tool("host_restore") is True
        assert any(
            schema["function"]["name"] == "host_restore"
            for schema in restored_session._session_orchestrator._tool_schemas
        )
        await restored_session.close()


async def test_hook_veto_tool_result_uses_error_prefix(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    calls: list[dict[str, object]] = []

    def blocked_handler(args: dict[str, object]) -> str:
        calls.append(dict(args))
        return "should not run"

    def veto(event: object) -> str | None:
        if getattr(event, "name", None) == "host_guarded":
            return "blocked by policy"
        return None

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "host_guarded",
                                "arguments": json.dumps({"value": "x"}),
                            },
                        }
                    ],
                },
                {"prompt_tokens": 10, "completion_tokens": 5},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "Done."},
                {"prompt_tokens": 20, "completion_tokens": 3},
                "stop",
            ),
        ]
    )
    async with Engine.ephemeral(
        views.EngineInput(
            connections=(views.ConnectionInput(name="c", api_key="k", default_model="m"),)
        )
    ) as engine:
        engine.register_host_tool(
            "host_guarded",
            description="Guarded host tool",
            parameters=_schema(),
            handler=blocked_handler,
            read_only=True,
        )
        engine.add_hook("pre_tool_use", veto)
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake
        await session.start()
        try:
            assert await session.submit("try") == "Done."
            assert calls == []
            tool_messages = [
                message
                for message in fake.requests[1]
                if message.get("role") == "tool"
            ]
            assert tool_messages
            assert str(tool_messages[-1].get("content")) == "Error: blocked by policy"
        finally:
            await session.close()


async def test_host_tool_status_is_rendered_in_agent_status(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    def handler(_args: dict[str, object]) -> str:
        return "ok"

    async with Engine.ephemeral() as engine:
        engine.register_host_tool(
            "host_status",
            description="Host status",
            parameters=_schema(),
            handler=handler,
            read_only=True,
            status=lambda sid: f"host_status: ready ({sid})",
        )
        engine.register_host_tool(
            "host_status_broken",
            description="Broken status",
            parameters=_schema(),
            handler=handler,
            read_only=True,
            status=lambda _sid: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        session = engine.create_session(ws)
        try:
            status = session._session_orchestrator._render_agent_status()
            assert f"host_status: ready ({session.session_id})" in status
            assert "boom" not in status
        finally:
            await session.close()
