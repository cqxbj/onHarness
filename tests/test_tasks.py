"""Tests for primitives/tasks, TurnQueue background batching, tasks/shell/subagent, and UI host."""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path

import pytest

from on_core import Engine, events, views
from on_core._internal.actions.tools import SUBAGENT_TOOLS
from on_core._internal.actions.tools.agent.manage_tasks import manage_tasks
from on_core._internal.actions.tools.shell.shell import run_shell
from on_core._internal.loop.queue import QueuedInput, TurnQueue
from on_core._internal.primitives.tasks import TaskRegistry, TaskResult


class _FakeLLM:
    """Minimal scripted LLM client for background-task integration tests."""

    def __init__(self, responses=None, *, gate: asyncio.Event | None = None) -> None:
        self._responses = list(responses or [])
        self._gate = gate
        self.calls: list[list[dict[str, object]]] = []
        self.connection = None
        self.model = "fake-model"
        self.name = "fake"
        self.configured = True
        self.closed = False

    async def chat(
        self,
        reasoning_effort,
        messages,
        tools=None,
        on_content=None,
        on_thinking=None,
        on_note=None,
        on_tool_stream=None,
    ):
        self.calls.append([dict(m) for m in messages])
        if self._gate is not None:
            await self._gate.wait()
        if not self._responses:
            return {"role": "assistant", "content": "ok"}, None, "stop"
        msg, usage, reason = self._responses.pop(0)
        if callable(msg):
            msg = msg(messages)
            if inspect.isawaitable(msg):
                msg = await msg
        if on_content and msg.get("content"):
            on_content(msg["content"])
        return dict(msg), usage, reason

    async def close(self) -> None:
        self.closed = True


async def test_task_registry_lifecycle_limit_and_dedup() -> None:
    changes: list[tuple[str, ...]] = []
    completed: list[TaskResult] = []
    registry = TaskRegistry(
        max_running=2,
        on_change=lambda tasks: changes.append(tuple(t.id for t in tasks)),
        on_complete=completed.append,
    )
    release_a = asyncio.Event()
    release_b = asyncio.Event()

    async def wait_event(ev: asyncio.Event, value: str) -> str:
        await ev.wait()
        return value

    t1 = registry.start(kind="test", label="first", runner=lambda: wait_event(release_a, "res-a"))
    t2 = registry.start(kind="test", label="second", runner=lambda: wait_event(release_b, "res-b"))
    assert (t1.id, t2.id) == ("t1", "t2")
    assert [t.id for t in registry.running()] == ["t1", "t2"]
    assert not registry.can_start()

    with pytest.raises(RuntimeError, match="limit reached"):
        registry.start(kind="test", label="third", runner=lambda: wait_event(release_a, "x"))

    # While running, query returns running status without consuming the task.
    mid = registry.query("t1")
    assert mid is not None and mid.status == "running"

    # Complete t1, pull via query before push claims it -> claim_completion returns None.
    release_a.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(completed) == 1 and completed[0].id == "t1" and completed[0].status == "done"
    assert [t.id for t in registry.running()] == ["t2"]

    # Cancelling an already-finished undelivered task never overwrites its status.
    cancel_status, cancel_res = registry.cancel("t1")
    assert cancel_status == "finished"
    assert cancel_res is not None and cancel_res.status == "done"

    pulled = registry.query("t1")
    assert pulled is not None and pulled.status == "done" and pulled.output == "res-a"
    assert registry.claim_completion("t1") is None
    assert registry.query("t1") is None

    # Complete t2, claim via push -> subsequent query returns None.
    release_b.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    pushed = registry.claim_completion("t2")
    assert pushed is not None and pushed.status == "done" and pushed.output == "res-b"
    assert registry.query("t2") is None
    assert changes[-1] == ()


async def test_task_registry_cancel_waits_for_cleanup_and_suppresses_push() -> None:
    completed: list[TaskResult] = []
    registry = TaskRegistry(max_running=2, on_complete=completed.append)
    cleaned = asyncio.Event()

    async def slow_cleanup() -> str:
        try:
            await asyncio.sleep(60)
            return "never"
        finally:
            await asyncio.sleep(0.02)
            cleaned.set()

    task = registry.start(kind="shell", label="sleep 60", runner=slow_cleanup)
    await asyncio.sleep(0)
    status, res = registry.cancel(task.id)
    assert status == "cancelled"
    assert res is not None and res.status == "cancelled"
    assert registry.running() == ()
    assert completed == []
    await registry.cancel_all()
    assert cleaned.is_set()

    # Same-tick cancel before task execution still awaits the cleanup hook.
    hook_ran = asyncio.Event()

    async def never_starts() -> str:
        await asyncio.sleep(60)
        return "never"

    t_early = registry.start(
        kind="shell",
        label="instant cancel",
        runner=never_starts,
        cleanup=lambda: _set_event(hook_ran),
    )
    status_early, _ = registry.cancel(t_early.id)
    assert status_early == "cancelled"
    await registry.cancel_all()
    assert hook_ran.is_set()

    async def instant() -> str:
        return "done"

    t2 = registry.start(kind="test", label="instant", runner=instant)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(registry.active()) == 1
    await registry.cancel_all()
    assert registry.active() == ()
    assert registry.claim_completion(t2.id) is None


async def _set_event(ev: asyncio.Event) -> None:
    ev.set()


async def test_task_registry_failure_becomes_failed_result() -> None:
    completed: list[TaskResult] = []
    registry = TaskRegistry(max_running=2, on_complete=completed.append)

    async def boom() -> str:
        raise ValueError("kaboom")

    task = registry.start(kind="test", label="boom", runner=boom)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(completed) == 1
    assert completed[0].id == task.id
    assert completed[0].status == "failed"
    assert "kaboom" in completed[0].output


async def test_turn_queue_separates_and_batches_background_entries() -> None:
    batches: list[tuple[tuple[str, ...], bool, bool]] = []

    async def execute_batch(entries: tuple[QueuedInput, ...], command_batch: bool):
        batches.append(
            (
                tuple(e.text for e in entries),
                command_batch,
                entries[0].background,
            )
        )
        return lambda: [e.completion.set_result("ok") for e in entries if not e.completion.done()]

    queue = TurnQueue(
        execute_batch=execute_batch,
        is_closed=lambda: False,
        is_busy=lambda: False,
        local_command=lambda: None,
        notice=lambda _text: None,
    )
    user_fut = queue.enqueue("hello")
    queue.enqueue_background("t1")
    queue.enqueue_background("t2")
    user_fut2 = queue.enqueue("world")
    await asyncio.gather(user_fut, user_fut2)
    await queue.wait_until_idle()

    assert batches == [
        (("hello",), False, False),
        (("t1", "t2"), False, True),
        (("world",), False, False),
    ]

    # discard_background leaves queued user prompts untouched.
    held = asyncio.Event()

    async def hold_execute(entries: tuple[QueuedInput, ...], command_batch: bool):
        if entries[0].text == "first":
            await held.wait()
        return lambda: [e.completion.set_result("ok") for e in entries if not e.completion.done()]

    queue2 = TurnQueue(
        execute_batch=hold_execute,
        is_closed=lambda: False,
        is_busy=lambda: False,
        local_command=lambda: None,
        notice=lambda _text: None,
    )
    f1 = queue2.enqueue("first")
    await asyncio.sleep(0)
    queue2.enqueue_background("t1")
    queue2.enqueue_background("t2")
    f_user = queue2.enqueue("keep me")
    assert queue2.discard_background("t1") == 1
    assert queue2.discard_background() == 1
    held.set()
    await asyncio.gather(f1, f_user)
    await queue2.wait_until_idle()


async def test_subagent_background_non_blocking_auto_push_and_cleanup(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    child_gate = asyncio.Event()
    parent_after_launch = asyncio.Event()
    seen_events: list[events.SessionEvent] = []

    parent_llm = _FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-sub",
                            "type": "function",
                            "function": {
                                "name": "subagent",
                                "arguments": json.dumps(
                                    {
                                        "description": "find entry",
                                        "prompt": "locate main",
                                        "mode": "background",
                                    }
                                ),
                            },
                        }
                    ],
                },
                {"prompt_tokens": 100, "completion_tokens": 10},
                "tool_calls",
            ),
            (
                lambda _msgs: (
                    parent_after_launch.set()
                    or {"role": "assistant", "content": "working while task runs"}
                ),
                {"prompt_tokens": 120, "completion_tokens": 10},
                "stop",
            ),
            (
                {"role": "assistant", "content": "got background report"},
                {"prompt_tokens": 150, "completion_tokens": 10},
                "stop",
            ),
        ]
    )
    child_llm = _FakeLLM(
        [
            (
                {"role": "assistant", "content": "entry is main.py"},
                {"prompt_tokens": 80, "completion_tokens": 12, "cached_tokens": 50},
                "stop",
            )
        ],
        gate=child_gate,
    )

    async with Engine() as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime.llm_client = parent_llm
        runtime._build_child_client = lambda connection, model: child_llm
        await session.start(on_event=seen_events.append)
        try:
            answer = await session.submit("start exploration")
            assert answer == "working while task runs"
            assert parent_after_launch.is_set()
            assert len(session.snapshot().tasks) == 1
            assert session.snapshot().tasks[0].kind == "subagent"

            # Unblock child and wait for the task to finish and auto-push turn to drain.
            child_gate.set()
            for _ in range(100):
                if session.snapshot().tasks == () and child_llm.closed:
                    break
                await asyncio.sleep(0.01)
            await session.wait_until_idle()

            assert session.snapshot().tasks == ()
            assert child_llm.closed is True
            assert runtime.cache_usage_totals()[0] == 50
            assert session.context_usage().last_prompt_tokens == 150

            turn_starts = [
                e for e in seen_events if isinstance(e, events.TurnStartedSessionEvent)
            ]
            assert turn_starts[1].user_messages == ()
            assert any(
                isinstance(e, events.NoticeSessionEvent) and "t1" in e.text and "done" in e.text
                for e in seen_events
            )
            assert any(
                "<task-result" in str(msg.get("content", ""))
                and "entry is main.py" in str(msg.get("content", ""))
                for msg in runtime._messages.messages
            )
            task_events = [
                e for e in seen_events if isinstance(e, events.TasksUpdatedSessionEvent)
            ]
            assert [tuple(t.id for t in e.tasks) for e in task_events] == [("t1",), ()]
        finally:
            await session.close()


async def test_subagent_background_pull_before_push_skips_duplicate_turn(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    child_gate = asyncio.Event()

    async def second_reply(_msgs):
        child_gate.set()
        await asyncio.sleep(0.05)
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-tasks",
                    "type": "function",
                    "function": {
                        "name": "manage_tasks",
                        "arguments": json.dumps({"id": "t1"}),
                    },
                }
            ],
        }

    parent_llm = _FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-sub",
                            "type": "function",
                            "function": {
                                "name": "subagent",
                                "arguments": json.dumps(
                                    {
                                        "description": "quick check",
                                        "prompt": "check",
                                        "mode": "background",
                                    }
                                ),
                            },
                        }
                    ],
                },
                None,
                "tool_calls",
            ),
            (second_reply, None, "tool_calls"),
            ({"role": "assistant", "content": "already read it"}, None, "stop"),
        ]
    )
    child_llm = _FakeLLM(
        [({"role": "assistant", "content": "unique-report-text"}, None, "stop")],
        gate=child_gate,
    )

    async with Engine() as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime.llm_client = parent_llm
        runtime._build_child_client = lambda connection, model: child_llm
        await session.start()
        try:
            assert await session.submit("go") == "already read it"
            await session.wait_until_idle()
            assert len(parent_llm.calls) == 3
            contents = [str(m.get("content", "")) for m in runtime._messages.messages]
            assert sum("unique-report-text" in c for c in contents) == 1
        finally:
            await session.close()


async def test_shell_background_mode_cancel_and_stop_turn_isolation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async with Engine() as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        await session.start()
        try:
            # Child toolset never gets tasks or subagent tools.
            assert all(tool.name not in ("manage_tasks", "subagent") for tool in SUBAGENT_TOOLS)

            view = runtime.tool_view()
            started = await run_shell(
                command=f"{sys.executable} -c 'import time; time.sleep(10)'",
                mode="background",
                view=view,
            )
            assert "Started background task t1" in started
            assert len(session.snapshot().tasks) == 1

            # stop_current_turn leaves background tasks running.
            session.stop_current_turn()
            assert len(session.snapshot().tasks) == 1
            assert "background_tasks (1 active):" in runtime._render_agent_status()
            assert "t1 [shell] running:" in runtime._render_agent_status()

            listed = await manage_tasks(view=view)
            assert "t1 [shell] running" in listed
            checked = await manage_tasks(id="t1", view=view)
            assert "still running" in checked

            assert "Error:" in await manage_tasks(cancel=True, view=view)
            assert "Error:" in await manage_tasks(id="t999", view=view)

            cancelled = await manage_tasks(id="t1", cancel=True, view=view)
            assert "Cancelled background task t1" in cancelled
            assert session.snapshot().tasks == ()
            assert "background_tasks" not in runtime._render_agent_status()

            from on_core._internal.loop.tool_dispatch import validate_tool_args

            assert (
                validate_tool_args(
                    runtime.tools["shell"],
                    "shell",
                    {"command": "echo hi", "mode": "invalid"},
                    ws,
                )
                == "Error: shell.mode must be one of: serial, parallel, background"
            )
            assert (
                validate_tool_args(
                    runtime.tools["subagent"],
                    "subagent",
                    {"description": "x", "prompt": "y", "mode": "serial"},
                    ws,
                )
                == "Error: subagent.mode must be one of: parallel, background"
            )
            with pytest.raises(ValueError, match="mode must be one of"):
                await run_shell(command="echo hi", mode="invalid", view=view)

            session.switch_agent("plan")
            from on_core._internal.loop.tool_dispatch import authorize_tool_call

            denial = await authorize_tool_call(
                runtime.tools["shell"],
                "shell",
                {"command": "echo hi", "mode": "background"},
                session=runtime,
                bridge=runtime._bridge,
            )
            assert denial is not None and "not available in plan mode" in denial.lower()
            assert session.snapshot().tasks == ()
        finally:
            await session.close()


async def test_clear_and_close_cancel_background_tasks(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    child_llm = _FakeLLM(gate=asyncio.Event())

    async with Engine() as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        runtime._build_child_client = lambda connection, model: child_llm
        await session.start()
        try:
            await runtime.run_subagent(
                agent="explore",
                description="hung task",
                prompt="wait forever",
                background=True,
            )
            assert len(session.snapshot().tasks) == 1
            await session.cancel_background_tasks()
            session.clear_conversation()
            assert session.snapshot().tasks == ()
            assert child_llm.closed is True

            child_llm2 = _FakeLLM(gate=asyncio.Event())
            runtime._build_child_client = lambda connection, model: child_llm2
            await runtime.run_subagent(
                agent="explore",
                description="hung task 2",
                prompt="wait forever",
                background=True,
            )
            assert len(session.snapshot().tasks) == 1
        finally:
            await session.close()
        assert child_llm2.closed is True


async def test_desktop_host_tasks_event_clear_and_remove_project(tmp_path: Path) -> None:
    from on_desktop.config import DesktopConfig
    from on_desktop.host import DesktopHost

    class _FakeWindow:
        width = 1200
        height = 800
        min_width = 960
        min_height = 640
        prevent_close = True
        title_bar_hidden = False
        title_bar_buttons_hidden = False
        bgcolor = None
        on_event = None

        async def destroy(self) -> None:
            return None

    class _FakePage:
        def __init__(self) -> None:
            self.window = _FakeWindow()
            self.services = []
            self.tasks: list[asyncio.Task[object]] = []

        def update(self) -> None:
            return None

        def run_task(self, handler, *args, **kwargs):
            task = asyncio.create_task(handler(*args, **kwargs))
            self.tasks.append(task)
            return task

    ws = tmp_path / "proj"
    ws.mkdir()
    page = _FakePage()
    child_llm = _FakeLLM(gate=asyncio.Event())

    async with Engine(data_dir=tmp_path / "data") as engine:
        engine.save_connection(views.ConnectionInput(name="c", api_key="k", default_model="m"))
        host = DesktopHost(
            page,  # type: ignore[arg-type]
            engine,
            DesktopConfig(workspace=str(ws), projects=(str(ws),)),
            tmp_path / "data" / "desktop.json",
            persist=False,
            fallback_workspace=ws,
        )
        await host.mount()
        await host.new_chat(ws)
        entry = host.active
        entry.session._session_orchestrator._build_child_client = lambda c, m: child_llm
        await entry.session._session_orchestrator.run_subagent(
            agent="explore",
            description="project task",
            prompt="wait",
            background=True,
        )
        assert len(host._snapshot().tasks) == 1
        assert entry.session.snapshot().tasks[0].kind == "subagent"

        await host.remove_project(ws)
        assert child_llm.closed is True
        assert entry.session.status().state == "closed"
        for task in page.tasks:
            task.cancel()
        await asyncio.gather(*page.tasks, return_exceptions=True)
