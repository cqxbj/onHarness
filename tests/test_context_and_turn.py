"""End-to-end turn execution, streaming events, prompt-cache notice, and compaction tests."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from pathlib import Path

import pytest
from conftest import FakeLLM

from on_core import Engine, events, views
from on_core._internal.actions.tools import PRIMARY_TOOLS, SUBAGENT_TOOLS
from on_core._internal.input.messages import (
    new_messages,
    record_usage,
    summarize_messages,
    usage,
)
from on_core._internal.input.tool_schemas import (
    PRIMARY_TOOL_SCHEMA_TOKENS,
    PRIMARY_TOOL_SCHEMAS,
    SUBAGENT_TOOL_SCHEMA_TOKENS,
    SUBAGENT_TOOL_SCHEMAS,
    build_tool_schemas,
)
from on_core._internal.state.checklist import ChecklistItemInternal


async def test_turn_emits_typed_events_and_deep_copies_tool_args(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "note.txt"
    target.write_text("hello world\n", encoding="utf-8")

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "Let me read the file.",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"path": str(target)}),
                            },
                        }
                    ],
                },
                {"prompt_tokens": 100, "completion_tokens": 20, "cached_tokens": 50},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "The file says hello world."},
                {"prompt_tokens": 140, "completion_tokens": 10, "cached_tokens": 100},
                "stop",
            ),
        ]
    )

    seen: list[events.SessionEvent] = []
    hook_args_mutated = False

    def mutating_hook(event: events.HookEvent) -> None:
        nonlocal hook_args_mutated
        if isinstance(event, events.PreToolUseHookEvent):
            event.args["path"] = "MUTATED"
            hook_args_mutated = True

    def on_event(event: events.SessionEvent) -> None:
        if isinstance(event, events.ToolCallSessionEvent):
            event.args["injected"] = True
        seen.append(event)

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        engine.add_hook("pre_tool_use", mutating_hook)
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake
        await session.start(on_event=on_event)
        try:
            answer = await session.submit("Read note.txt")
        finally:
            await session.close()

    assert answer == "The file says hello world."
    assert hook_args_mutated is True
    assert isinstance(seen[0], events.TurnStartedSessionEvent)
    assert isinstance(seen[-1], events.TurnFinishedSessionEvent)
    assert seen[-1].error is None
    assert seen[-1].cancelled is False
    assert any(isinstance(e, events.ThinkingDeltaSessionEvent) for e in seen)
    assert any(isinstance(e, events.ToolStreamSessionEvent) for e in seen)
    assert any(isinstance(e, events.TextDeltaSessionEvent) for e in seen)

    tool_call_event = next(e for e in seen if isinstance(e, events.ToolCallSessionEvent))
    assert tool_call_event.name == "read"
    tool_result = next(e for e in seen if isinstance(e, events.ToolResultSessionEvent))
    assert "hello world" in tool_result.result

    usage_events = [e for e in seen if isinstance(e, events.UsageUpdatedSessionEvent)]
    assert usage_events
    assert isinstance(usage_events[-1].usage, views.ContextUsageOutput)
    assert usage_events[-1].usage.total_cached_tokens == 150


async def test_multiple_none_id_tool_calls_each_get_matching_result(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("alpha", encoding="utf-8")
    (ws / "b.txt").write_text("beta", encoding="utf-8")

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": None,
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"path": str(ws / "a.txt")}),
                            },
                        },
                        {
                            "id": None,
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"path": str(ws / "b.txt")}),
                            },
                        },
                    ],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "read both"},
                {"prompt_tokens": 80, "completion_tokens": 5},
                "stop",
            ),
        ]
    )

    tool_results: list[events.ToolResultSessionEvent] = []
    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake

        def on_tool_result(e: events.SessionEvent) -> None:
            if isinstance(e, events.ToolResultSessionEvent):
                tool_results.append(e)

        await session.start(on_event=on_tool_result)
        try:
            assert await session.submit("read both") == "read both"
        finally:
            await session.close()

    assert len(tool_results) == 2
    # Parallel read results may arrive as events in completion order; the
    # history messages still follow the model's emitted order.
    assert any("alpha" in result.result for result in tool_results)
    assert any("beta" in result.result for result in tool_results)
    tool_messages = [
        m.get("content") for m in fake.requests[1] if m.get("role") == "tool"
    ]
    assert "alpha" in str(tool_messages[0])
    assert "beta" in str(tool_messages[1])


def test_read_only_tools_are_parallel_while_mutating_tools_stay_serial() -> None:
    from on_core._internal.actions.tools import ToolMode

    tools = {tool.name: tool for tool in PRIMARY_TOOLS}
    parallel = {
        "read",
        "glob",
        "grep",
        "skill",
        "mcp_list",
        "web_search",
        "web_fetch",
        "memory_search",
    }
    serial = {
        "edit",
        "write",
        "checklist",
        "manage_tasks",
        "memory_write",
        "ask_user",
    }
    assert "multi_edit" not in tools
    assert {name for name, tool in tools.items() if tool.modes == (ToolMode.PARALLEL,)} == parallel
    assert {name for name, tool in tools.items() if tool.modes == (ToolMode.SERIAL,)} == serial
    assert tools["shell"].modes == (ToolMode.SERIAL, ToolMode.PARALLEL, ToolMode.BACKGROUND)
    assert tools["mcp_call"].modes == (ToolMode.SERIAL, ToolMode.PARALLEL)
    assert tools["subagent"].modes == (ToolMode.PARALLEL, ToolMode.BACKGROUND)


async def test_read_only_calls_run_concurrently_and_keep_emitted_order(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from on_core._internal.actions.tools.files.read import READ_TOOL
    from on_core._internal.state.constants import PARALLEL_TOOL_MAX

    ws = tmp_path / "ws"
    ws.mkdir()
    names = ("a", "b", "c", "d", "e", "f")
    paths = []
    for name in names:
        path = ws / f"{name}.txt"
        path.write_text(name, encoding="utf-8")
        paths.append(path)

    active = 0
    peak = 0

    async def slow_read(path: str) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.03)
        finally:
            active -= 1
        return f"read:{Path(path).name}"

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{name}",
                            "type": "function",
                            "function": {
                                "name": "read",
                                "arguments": json.dumps({"path": str(path)}),
                            },
                        }
                        for name, path in zip(names, paths)
                    ],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "read all"},
                {"prompt_tokens": 80, "completion_tokens": 5},
                "stop",
            ),
        ]
    )

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime.tools["read"] = replace(READ_TOOL, func=slow_read)
        runtime.llm_client = fake
        await session.start()
        try:
            assert await session.submit("read all") == "read all"
        finally:
            await session.close()

    assert peak == PARALLEL_TOOL_MAX
    tool_contents = [
        m.get("content") for m in fake.requests[1] if m.get("role") == "tool"
    ]
    assert tool_contents == [f"read:{name}.txt" for name in names]


async def test_mutating_tools_stay_serial_when_emitted_together(tmp_path: Path) -> None:
    from dataclasses import replace

    from on_core._internal.actions.tools.files.edit import WRITE_TOOL

    ws = tmp_path / "ws"
    ws.mkdir()
    names = ("a", "b")
    paths = [ws / f"{name}.txt" for name in names]

    active = 0
    peak = 0

    async def slow_write(path: str, content: str) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.02)
        finally:
            active -= 1
        return f"wrote:{Path(path).name}:{content}"

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call-{name}",
                            "type": "function",
                            "function": {
                                "name": "write",
                                "arguments": json.dumps(
                                    {"path": str(path), "content": name}
                                ),
                            },
                        }
                        for name, path in zip(names, paths)
                    ],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "wrote all"},
                {"prompt_tokens": 80, "completion_tokens": 5},
                "stop",
            ),
        ]
    )

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime.tools["write"] = replace(WRITE_TOOL, func=slow_write)
        runtime.llm_client = fake
        await session.start()
        try:
            assert await session.submit("write both") == "wrote all"
        finally:
            await session.close()

    assert peak == 1
    tool_contents = [
        m.get("content") for m in fake.requests[1] if m.get("role") == "tool"
    ]
    assert tool_contents == [f"wrote:{name}.txt:{name}" for name in names]


async def test_shell_parallel_opt_in_runs_concurrently_and_default_stays_serial(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from on_core._internal.actions.tools.shell.shell import SHELL_TOOL

    ws = tmp_path / "ws"
    ws.mkdir()

    active = 0
    peak = 0

    async def slow_shell(
        command: str,
        timeout: int = 120000,
        mode: str = "serial",
        *,
        view,
    ) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.03)
        finally:
            active -= 1
        return f"shell:{command}:{mode}"

    def shell_call(call_id: str, command: str, mode: str | None) -> dict[str, object]:
        args: dict[str, object] = {"command": command}
        if mode is not None:
            args["mode"] = mode
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "shell", "arguments": json.dumps(args)},
        }

    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        shell_call("c1", "first", "parallel"),
                        shell_call("c2", "second", "parallel"),
                    ],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "parallel done"},
                {"prompt_tokens": 80, "completion_tokens": 5},
                "stop",
            ),
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        shell_call("c3", "third", None),
                        shell_call("c4", "fourth", None),
                    ],
                },
                {"prompt_tokens": 50, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "serial done"},
                {"prompt_tokens": 80, "completion_tokens": 5},
                "stop",
            ),
        ]
    )

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime.tools["shell"] = replace(SHELL_TOOL, func=slow_shell)
        runtime.llm_client = fake
        await session.start()
        session.switch_agent("trust")
        try:
            assert await session.submit("parallel") == "parallel done"
            assert peak == 2
            peak = 0
            assert await session.submit("serial") == "serial done"
            assert peak == 1
        finally:
            await session.close()

    assert peak == 1
    first_results = [
        m.get("content") for m in fake.requests[1] if m.get("role") == "tool"
    ]
    assert first_results == ["shell:first:parallel", "shell:second:parallel"]
    all_results = [
        m.get("content") for m in fake.requests[3] if m.get("role") == "tool"
    ]
    assert all_results[-2:] == ["shell:third:serial", "shell:fourth:serial"]


async def test_completed_checklist_clears_at_next_turn_and_emit_typed_event(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    checklist_events: list[tuple[views.ChecklistItemOutput, ...]] = []

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = FakeLLM()
        await session.start(
            on_event=lambda e: checklist_events.append(e.checklist)
            if isinstance(e, events.ChecklistUpdatedSessionEvent)
            else None
        )
        try:
            done_item = ChecklistItemInternal(content="finish step", status="completed")
            session._session_orchestrator.apply_checklist((done_item,))
            assert len(session.snapshot().checklist) == 1
            assert checklist_events[-1] == (
                views.ChecklistItemOutput(content="finish step", status="completed"),
            )

            await session.submit("next step")
            assert session.snapshot().checklist == ()
            assert checklist_events[-1] == ()
        finally:
            await session.close()


async def test_session_view_tools_run_on_event_loop_thread(tmp_path: Path) -> None:
    import inspect
    import threading
    from dataclasses import replace

    from on_core._internal.loop.tool_dispatch import call_tool_function

    ws = tmp_path / "ws"
    ws.mkdir()
    main_thread = threading.get_ident()
    checklist_threads: list[int] = []
    memory_threads: list[int] = []
    mcp_threads: list[int] = []

    class FakeMcp:
        def list_tools(self, *, server=None, tool=None, query=None) -> str:
            mcp_threads.append(threading.get_ident())
            return "srv / ping"

    async with Engine() as engine:
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        view = runtime.tool_view()
        assert view.memory_dir is not None
        for name in ("checklist", "memory_search", "memory_write", "mcp_list"):
            assert inspect.iscoroutinefunction(runtime.tools[name].func), name

        await session.start(
            on_event=lambda event: checklist_threads.append(threading.get_ident())
            if isinstance(event, events.ChecklistUpdatedSessionEvent)
            else None
        )
        engine.subscribe(
            lambda domain: memory_threads.append(threading.get_ident())
            if domain == "memories"
            else None
        )
        try:
            checklist_out = await call_tool_function(
                runtime.tools,
                "checklist",
                {"items": [{"content": "ship the fix", "status": "in_progress"}]},
                view=view,
                call_id="t1",
                outputs_dir=runtime.outputs_dir,
            )
            assert "ship the fix" in checklist_out
            assert checklist_threads == [main_thread]

            cleared_out = await call_tool_function(
                runtime.tools,
                "checklist",
                {"items": []},
                view=view,
                call_id="t2",
                outputs_dir=runtime.outputs_dir,
            )
            assert cleared_out == "Cleared checklist."
            assert session.snapshot().checklist == ()

            delta_err = await call_tool_function(
                runtime.tools,
                "checklist",
                {"updates": [{"index": 1, "status": "completed"}]},
                view=view,
                call_id="t3",
                outputs_dir=runtime.outputs_dir,
            )
            assert delta_err.startswith("Error:")

            write_out = await call_tool_function(
                runtime.tools,
                "memory_write",
                {"action": "create", "scope": "user", "content": "loop-thread memory"},
                view=view,
                call_id="m1",
                outputs_dir=runtime.outputs_dir,
            )
            assert "Created memory" in write_out
            assert memory_threads == [main_thread]

            search_out = await call_tool_function(
                runtime.tools,
                "memory_search",
                {"query": "loop-thread"},
                view=view,
                call_id="m2",
                outputs_dir=runtime.outputs_dir,
            )
            assert "loop-thread memory" in search_out

            listed = await call_tool_function(
                runtime.tools,
                "mcp_list",
                {},
                view=replace(view, mcp_manager=FakeMcp()),
                call_id="mcp1",
                outputs_dir=runtime.outputs_dir,
            )
            assert "ping" in listed
            assert mcp_threads == [main_thread]
        finally:
            await session.close()


async def test_compaction_replaces_history_with_summary() -> None:
    msgs = new_messages("system prompt", context_window=2_000, compact_at_percent=80)
    for i in range(6):
        msgs.messages.append({"role": "user", "content": f"question {i}"})
        msgs.messages.append({"role": "assistant", "content": f"answer {i}"})

    fake = FakeLLM([({"role": "assistant", "content": "Concise summary."}, None, "stop")])
    result = await summarize_messages(msgs, fake, "Summarize the conversation.")
    assert result.error is None
    assert result.changed is True
    assert result.summary == "Concise summary."
    assert msgs.messages[0]["role"] == "system"
    assert any("Concise summary." in str(m.get("content", "")) for m in msgs.messages)
    assert len(msgs.messages) < 12


@pytest.mark.parametrize("finish_reason", ["length", "content_filter"])
async def test_truncated_summary_preserves_history_and_usage(finish_reason: str) -> None:
    msgs = new_messages("system prompt", context_window=2_000, compact_at_percent=80)
    msgs.messages.append({"role": "user", "content": "Remember this detail."})
    msgs.messages.append({"role": "assistant", "content": "Noted."})
    record_usage(msgs, {"prompt_tokens": 500, "completion_tokens": 50})
    before = deepcopy(msgs)
    fake = FakeLLM([({"role": "assistant", "content": "Partial summary"}, None, finish_reason)])

    result = await summarize_messages(msgs, fake, "Summarize the conversation.")

    assert result.error and finish_reason in result.error
    assert not result.changed
    assert result.summary is None
    assert msgs == before


async def test_session_compact_returns_structured_compaction_result(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake = FakeLLM(
        [
            ({"role": "assistant", "content": "answer 1"}, None, "stop"),
            ({"role": "assistant", "content": "answer 2"}, None, "stop"),
            ({"role": "assistant", "content": "Short recap."}, None, "stop"),
        ]
    )
    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake
        await session.start()
        try:
            # Empty history -> structured no-op.
            noop = await session.compact()
            assert isinstance(noop, views.CompactionOutput)
            assert noop.changed is False
            assert noop.summarized_messages == 0
            assert noop.summary is None
            assert noop.error is None
            assert noop.message == "Nothing to compact"

            # After turns -> immediate compact() works without manual wait_until_idle().
            await session.submit("question 1")
            await session.submit("question 2")
            res = await session.compact()
            assert isinstance(res, views.CompactionOutput)
            assert res.changed is True
            assert res.summarized_messages > 0
            assert res.summary == "Short recap."
            assert res.error is None
            assert "Short recap." in res.message
            assert not hasattr(events.UsageUpdatedSessionEvent, "from_values")
            assert not hasattr(events.ChecklistUpdatedSessionEvent, "from_pairs")
        finally:
            await session.close()


def test_tool_schema_descriptions_are_strings() -> None:
    def check(node: object, path: str) -> None:
        assert isinstance(node, dict), path
        if "description" in node:
            assert isinstance(node["description"], str), f"{path}.description"
        node_type = node.get("type")
        if node_type == "object":
            properties = node.get("properties", {})
            assert isinstance(properties, dict), f"{path}.properties"
            for name, child in properties.items():
                check(child, f"{path}.properties.{name}")
        elif node_type == "array":
            check(node.get("items"), f"{path}.items")

    for tool in (*PRIMARY_TOOLS, *SUBAGENT_TOOLS):
        check(tool.parameters, f"{tool.name}.parameters")


def test_tool_schemas_projection_and_fallback_token_estimate() -> None:
    assert [s["function"]["name"] for s in PRIMARY_TOOL_SCHEMAS] == [t.name for t in PRIMARY_TOOLS]
    assert [s["function"]["name"] for s in SUBAGENT_TOOL_SCHEMAS] == [
        t.name for t in SUBAGENT_TOOLS
    ]
    assert build_tool_schemas(PRIMARY_TOOLS) == list(PRIMARY_TOOL_SCHEMAS)
    assert PRIMARY_TOOL_SCHEMA_TOKENS > SUBAGENT_TOOL_SCHEMA_TOKENS > 0

    without_tools = new_messages("system prompt", context_window=100_000, compact_at_percent=80)
    with_tools = new_messages(
        "system prompt",
        context_window=100_000,
        compact_at_percent=80,
        tool_schema_tokens=PRIMARY_TOOL_SCHEMA_TOKENS,
    )
    snap_without = usage(without_tools)
    snap_with = usage(with_tools)
    assert snap_with.estimated is True
    assert snap_with.context_tokens - snap_without.context_tokens == PRIMARY_TOOL_SCHEMA_TOKENS

    # Provider-reported usage already includes tool schemas, so measured wins.
    record_usage(with_tools, {"prompt_tokens": 500, "completion_tokens": 50})
    measured = usage(with_tools)
    assert measured.estimated is False
    assert measured.context_tokens == 550


async def test_cancellation_mid_turn_leaves_turn_finished_cancelled(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    entered = asyncio.Event()
    finished: list[events.TurnFinishedSessionEvent] = []

    async def slow_call(_msgs) -> None:
        entered.set()
        await asyncio.sleep(10)

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = FakeLLM(on_call=slow_call)

        def on_finished(e: events.SessionEvent) -> None:
            if isinstance(e, events.TurnFinishedSessionEvent):
                finished.append(e)

        await session.start(on_event=on_finished)
        fut = session.submit("wait forever")
        await entered.wait()
        session.stop_current_turn()
        try:
            await asyncio.wait_for(fut, timeout=2.0)
        except asyncio.CancelledError:
            pass
        await session.wait_until_idle()
        await session.close()

    assert finished and finished[-1].cancelled is True


async def test_web_toggle_keeps_tool_schema_invariant_for_prompt_cache(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    schemas_seen: list[list[str]] = []

    class SchemaCapturingLLM(FakeLLM):
        async def chat(self, reasoning_effort, messages, tools=None, **kwargs):
            schemas_seen.append([t["function"]["name"] for t in (tools or [])])
            return await super().chat(reasoning_effort, messages, tools=tools, **kwargs)

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = SchemaCapturingLLM()
        await session.start()
        try:
            assert session.snapshot().web_search_enabled is False
            await session.submit("turn 1")
            session.set_web_search_enabled(True)
            await session.submit("turn 2")
        finally:
            await session.close()

    assert len(schemas_seen) == 2
    assert schemas_seen[0] == schemas_seen[1]
    assert "web_search" in schemas_seen[0]
    assert "web_fetch" in schemas_seen[0]


async def test_subagent_runs_isolated_child_and_rolls_cache_usage_to_parent(tmp_path: Path) -> None:
    import pytest

    from on_core._internal.loop.subagent import run_subagent_session

    ws = tmp_path / "ws"
    ws.mkdir()
    fake_parent = FakeLLM()
    fake_child = FakeLLM(
        [
            (
                {"role": "assistant", "content": "explored result"},
                {"prompt_tokens": 100, "completion_tokens": 15, "cached_tokens": 60},
                "stop",
            )
        ]
    )

    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        parent = engine.create_session(ws)
        runtime = parent._session_orchestrator
        runtime.llm_client = fake_parent
        runtime._build_child_client = lambda connection, model: fake_child
        await parent.start()
        try:
            result = await run_subagent_session(runtime, agent="explore", prompt="find entry point")
            assert result == "explored result"
            assert runtime.cache_usage_totals()[0] == 60
            # The child owns its client and closes it; the parent's stays open.
            assert fake_child.closed is True
            assert fake_parent.closed is False

            with pytest.raises(ValueError, match="unknown subagent"):
                await run_subagent_session(runtime, agent="missing", prompt="nope")
        finally:
            await parent.close()


async def test_system_prompt_stays_frozen_after_start_and_agent_switch(
    tmp_path: Path,
) -> None:
    import copy

    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine() as engine:
        engine.save_memory(views.MemoryInput(content="remember alpha"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        created_prompt = copy.deepcopy(runtime._messages.messages[0]["content"])
        assert "cwd:" in created_prompt
        assert str(ws.resolve()) in created_prompt
        # The frozen memory snapshot carries explicit guidance to query live
        # memories via memory_search instead of refreshing the system prompt.
        assert "session-start snapshot" in created_prompt
        assert "memory_search" in created_prompt
        await session.start()
        started_prompt = runtime._messages.messages[0]["content"]
        assert started_prompt == created_prompt

        engine.save_memory(views.MemoryInput(content="remember beta"))
        engine.delete_memory(engine.memories()[0].id)
        session.switch_agent("trust")
        assert runtime._messages.messages[0]["content"] == created_prompt
        assert "remember alpha" in created_prompt
        assert "remember beta" not in created_prompt
        await session.close()


async def test_memory_tools_use_live_disk_while_prompt_stays_frozen(tmp_path: Path) -> None:
    import copy

    from on_core._internal.loop.tool_dispatch import call_tool_function

    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine() as engine:
        engine.save_memory(views.MemoryInput(content="remember alpha"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        prompt = copy.deepcopy(runtime._messages.messages[0]["content"])
        assert "remember alpha" in prompt

        await session.start()
        view = runtime.tool_view()

        # Engine-side writes after session creation are visible immediately.
        beta = engine.save_memory(views.MemoryInput(content="remember beta"))
        found_beta = await call_tool_function(
            runtime.tools,
            "memory_search",
            {"query": "beta"},
            view=view,
            call_id="mem-live-1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "remember beta" in found_beta

        # Engine-side deletion is visible immediately too.
        alpha = next(m for m in engine.memories() if m.content == "remember alpha")
        engine.delete_memory(alpha.id)
        found_alpha = await call_tool_function(
            runtime.tools,
            "memory_search",
            {"query": "alpha"},
            view=view,
            call_id="mem-live-2",
            outputs_dir=runtime.outputs_dir,
        )
        assert "No memories found" in found_alpha

        # Tool-side writes hit disk and Engine reads them immediately.
        written = await call_tool_function(
            runtime.tools,
            "memory_write",
            {"action": "create", "scope": "user", "content": "remember gamma"},
            view=view,
            call_id="mem-live-3",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Created memory" in written
        contents = {m.content for m in engine.memories()}
        assert contents == {"remember beta", "remember gamma"}
        assert beta.id in {m.id for m in engine.memories()}

        # The system prompt keeps its creation-time snapshot.
        assert runtime._messages.messages[0]["content"] == prompt
        assert "remember alpha" in prompt
        assert "remember beta" not in prompt
        assert "remember gamma" not in prompt
        await session.close()
