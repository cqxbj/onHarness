"""Domain-agnostic background task registry (pure stdlib asyncio primitive).

Owns task ID allocation, concurrency limits, irreversible status transitions
(``running -> done | failed | cancelled``), single-delivery deduplication
between push notifications and pull lookups, cancellation, and full cleanup.

Zero domain knowledge: callers supply runner coroutines (which own their own
timeouts, partial-output capture, and resource cleanup in ``try/finally``) and
adapt ``TaskSnapshot`` / ``TaskResult`` to their own queues, tools, or UIs.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "TaskCancelStatus",
    "TaskRegistry",
    "TaskResult",
    "TaskSnapshot",
    "TaskStatus",
]

TaskStatus = Literal["running", "done", "failed", "cancelled"]
TaskCancelStatus = Literal["cancelled", "finished", "missing"]


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    """Lightweight read-only view of one running background task."""

    id: str
    kind: str
    label: str
    started_at: float


@dataclass(frozen=True, slots=True)
class TaskResult:
    """Point-in-time status and optional output for one background task."""

    id: str
    kind: str
    label: str
    status: TaskStatus
    output: str
    started_at: float
    finished_at: float = 0.0


@dataclass(slots=True)
class _TaskEntry:
    id: str
    kind: str
    label: str
    started_at: float
    status: TaskStatus = "running"
    output: str = ""
    finished_at: float = 0.0
    delivered: bool = False
    started: bool = False
    task: asyncio.Task[None] | None = None
    cleanup: Callable[[], Awaitable[None]] | None = None


def _to_snapshot(entry: _TaskEntry) -> TaskSnapshot:
    return TaskSnapshot(
        id=entry.id,
        kind=entry.kind,
        label=entry.label,
        started_at=entry.started_at,
    )


def _to_result(entry: _TaskEntry, *, include_output: bool = True) -> TaskResult:
    return TaskResult(
        id=entry.id,
        kind=entry.kind,
        label=entry.label,
        status=entry.status,
        output=entry.output if include_output else "",
        started_at=entry.started_at,
        finished_at=entry.finished_at,
    )


async def _run_cleanup(entry: _TaskEntry) -> None:
    """Await and clear ``entry.cleanup`` once, swallowing cleanup errors."""
    cleanup = entry.cleanup
    entry.cleanup = None
    if cleanup is None:
        return
    try:
        await cleanup()
    except Exception:  # noqa: BLE001 - best-effort cleanup
        pass


class TaskRegistry:
    """In-memory registry of running and undelivered background asyncio tasks.

    Delivery invariant:
      * A naturally finished task (``done`` / ``failed``) stays in
        ``_undelivered`` and triggers ``on_complete`` once.
      * Pulling it via :meth:`query` or claiming it for delivery via
        :meth:`claim_completion` marks it delivered and removes it, so push and
        pull never deliver the same result twice.
      * Cancelling via :meth:`cancel` transitions immediately to ``cancelled``,
        marks it delivered (no redundant completion push), and tracks the
        underlying task until cleanup finishes so :meth:`cancel_all` waits for
        every cancelled task to settle.
    """

    def __init__(
        self,
        *,
        max_running: int,
        on_change: Callable[[tuple[TaskSnapshot, ...]], None] | None = None,
        on_complete: Callable[[TaskResult], None] | None = None,
    ) -> None:
        if isinstance(max_running, bool) or not isinstance(max_running, int) or max_running < 1:
            raise ValueError("max_running must be a positive integer")
        self._max_running = max_running
        self._on_change = on_change
        self._on_complete = on_complete
        self._next_id = 1
        self._running: dict[str, _TaskEntry] = {}
        self._undelivered: dict[str, _TaskEntry] = {}
        self._cancelling: dict[asyncio.Task[None], _TaskEntry] = {}
        self._suppress_complete = False

    @property
    def max_running(self) -> int:
        return self._max_running

    def can_start(self) -> bool:
        """Whether another task may start without exceeding ``max_running``."""
        return len(self._running) < self._max_running

    def running(self) -> tuple[TaskSnapshot, ...]:
        """Snapshots of all currently running tasks in start order."""
        return tuple(_to_snapshot(entry) for entry in self._running.values())

    def active(self) -> tuple[TaskResult, ...]:
        """Running and finished-but-undelivered tasks (metadata only)."""
        return tuple(
            _to_result(entry, include_output=False)
            for entry in (*self._running.values(), *self._undelivered.values())
        )

    def start(
        self,
        *,
        kind: str,
        label: str,
        runner: Callable[[], Awaitable[str]],
        cleanup: Callable[[], Awaitable[None]] | None = None,
    ) -> TaskSnapshot:
        """Synchronously admit and schedule one background task.

        Raises ``RuntimeError`` when ``max_running`` is already reached or no
        event loop is running. No ``await`` happens before admission, so
        concurrent calls on the same loop cannot exceed ``max_running``.
        ``cleanup``, if given, is awaited even when the task is cancelled before
        it begins executing.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as exc:
            raise RuntimeError("background tasks require a running event loop") from exc
        if not self.can_start():
            raise RuntimeError(
                f"background task limit reached ({self._max_running} running); "
                "wait for a task to finish or cancel one with manage_tasks(id=..., cancel=true)"
            )
        task_id = f"t{self._next_id}"
        self._next_id += 1
        entry = _TaskEntry(
            id=task_id,
            kind=kind,
            label=label,
            started_at=time.time(),
            cleanup=cleanup,
        )
        self._running[task_id] = entry
        entry.task = loop.create_task(self._run(entry, runner))
        self._emit_change()
        return _to_snapshot(entry)

    def query(self, task_id: str) -> TaskResult | None:
        """Non-blocking lookup: return running status, or claim an undelivered result."""
        entry = self._running.get(task_id)
        if entry is not None:
            return _to_result(entry)
        entry = self._undelivered.pop(task_id, None)
        if entry is not None:
            entry.delivered = True
            return _to_result(entry)
        return None

    def claim_completion(self, task_id: str) -> TaskResult | None:
        """Claim an undelivered finished task for automatic push delivery."""
        entry = self._undelivered.pop(task_id, None)
        if entry is None:
            return None
        entry.delivered = True
        return _to_result(entry)

    def cancel(self, task_id: str) -> tuple[TaskCancelStatus, TaskResult | None]:
        """Cancel a running task immediately and suppress its completion push."""
        entry = self._running.pop(task_id, None)
        if entry is not None:
            self._mark_cancelled(entry, current=None)
            self._emit_change()
            return "cancelled", _to_result(entry)
        finished = self._undelivered.get(task_id)
        if finished is not None:
            return "finished", _to_result(finished)
        return "missing", None

    def cancel_all_nowait(self) -> None:
        """Synchronously cancel all running tasks and drop undelivered results."""
        had_running = bool(self._running)
        entries = list(self._running.values())
        self._running.clear()
        self._undelivered.clear()
        current = _current_task()
        for entry in entries:
            self._mark_cancelled(entry, current=current)
        if had_running:
            self._emit_change()

    async def cancel_all(self) -> None:
        """Cancel all running tasks, drop undelivered results, and await cleanup."""
        self._suppress_complete = True
        try:
            self.cancel_all_nowait()
            current = _current_task()
            pending = [
                (task, entry)
                for task, entry in list(self._cancelling.items())
                if task is not current
            ]
            if pending:
                await asyncio.gather(
                    *(task for task, _ in pending if not task.done()),
                    return_exceptions=True,
                )
            for task, entry in pending:
                # Tasks cancelled before their first loop step never entered _run.
                if not entry.started:
                    await _run_cleanup(entry)
                self._cancelling.pop(task, None)
        finally:
            self._suppress_complete = False

    def _mark_cancelled(
        self, entry: _TaskEntry, *, current: asyncio.Task[object] | None
    ) -> None:
        entry.status = "cancelled"
        entry.output = "Cancelled."
        entry.finished_at = time.time()
        entry.delivered = True
        task = entry.task
        if task is not None and task is not current and not task.done():
            self._track_cancelling(task, entry)
            task.cancel()

    def _track_cancelling(self, task: asyncio.Task[None], entry: _TaskEntry) -> None:
        self._cancelling[task] = entry

        def _on_done(done: asyncio.Task[None]) -> None:
            if entry.started or entry.cleanup is None:
                self._cancelling.pop(done, None)

        task.add_done_callback(_on_done)

    async def _run(
        self,
        entry: _TaskEntry,
        runner: Callable[[], Awaitable[str]],
    ) -> None:
        entry.started = True
        try:
            try:
                output = await runner()
                status: TaskStatus = "done"
            except asyncio.CancelledError:
                output = "Cancelled."
                status = "cancelled"
            except Exception as exc:  # noqa: BLE001 - normalized to failed task
                output = str(exc) or type(exc).__name__
                status = "failed"
        finally:
            await _run_cleanup(entry)
        self._finish(entry, status, output)

    def _finish(self, entry: _TaskEntry, status: TaskStatus, output: str) -> None:
        if entry.status != "running":
            return
        entry.status = status
        entry.output = output
        entry.finished_at = time.time()
        self._running.pop(entry.id, None)
        if self._suppress_complete or entry.delivered:
            self._emit_change()
            return
        self._undelivered[entry.id] = entry
        self._emit_change()
        if self._on_complete is not None:
            try:
                self._on_complete(_to_result(entry))
            except Exception:  # noqa: BLE001 - isolate host callback errors
                pass

    def _emit_change(self) -> None:
        if self._on_change is None:
            return
        try:
            self._on_change(self.running())
        except Exception:  # noqa: BLE001 - isolate host callback errors
            pass


def _current_task() -> asyncio.Task[object] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None
