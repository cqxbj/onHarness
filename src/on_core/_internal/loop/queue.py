"""FIFO turn queue: batching, cancellation, and idle coordination."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..input.commands import is_command


@dataclass(slots=True)
class QueuedInput:
    """One raw input (or background task completion id) and its completion future."""

    text: str
    completion: asyncio.Future[str | None]
    background: bool = False


def _retrieve_completion_exception(
    completion: asyncio.Future[str | None],
) -> None:
    """Mark a never-awaited future exception retrieved (UI callers ignore it)."""
    if not completion.cancelled():
        completion.exception()


class TurnQueue:
    """Per-session FIFO queue that turns submitted inputs into turns.

    Owns queued inputs, batch boundaries, the runner/current-turn tasks, and
    the idle event. Batch execution, session state, and UI notification stay
    with the caller through the injected callbacks.

    Batch boundary rules:
      * contiguous non-command inputs -> one multi-message turn
      * any slash-prefixed input -> one separate command boundary
      * a frontend local command hook may consume a command first
    """

    def __init__(
        self,
        *,
        execute_batch: Callable[
            [tuple[QueuedInput, ...], bool],
            Awaitable[Callable[[], None] | None],
        ],
        is_closed: Callable[[], bool],
        is_busy: Callable[[], bool],
        local_command: Callable[[], Callable[[str], Awaitable[bool]] | None],
        notice: Callable[[str], None],
    ) -> None:
        self._execute_batch = execute_batch
        self._is_closed = is_closed
        self._is_busy = is_busy
        self._local_command = local_command
        self._notice = notice
        self._pending: deque[QueuedInput] = deque()
        self._runner_task: asyncio.Task[None] | None = None
        self._current_task: asyncio.Task[None] | None = None
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._not_busy_event = asyncio.Event()
        self._not_busy_event.set()

    @property
    def pending_inputs(self) -> tuple[str, ...]:
        """Raw inputs waiting in this session's FIFO queue."""
        return tuple(item.text for item in self._pending)

    @property
    def active(self) -> bool:
        """Whether a runner task or pending inputs still exist."""
        runner = self._runner_task
        return bool(self._pending) or (runner is not None and not runner.done())

    def enqueue(self, text: str) -> asyncio.Future[str | None]:
        """Append one validated raw input and ensure a runner is scheduled."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as exc:
            raise RuntimeError("submit requires a running event loop") from exc
        completion: asyncio.Future[str | None] = loop.create_future()
        completion.add_done_callback(_retrieve_completion_exception)
        self._idle_event.clear()
        self._pending.append(QueuedInput(text, completion))
        runner = self._runner_task
        if runner is None or runner.done():
            self._runner_task = loop.create_task(self._drain())
        return completion

    def enqueue_background(self, text: str) -> None:
        """Append one background completion item without mixing with user prompts."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        completion: asyncio.Future[str | None] = loop.create_future()
        completion.add_done_callback(_retrieve_completion_exception)
        self._idle_event.clear()
        self._pending.append(QueuedInput(text, completion, background=True))
        runner = self._runner_task
        if runner is None or runner.done():
            self._runner_task = loop.create_task(self._drain())

    def discard_background(self, text: str | None = None) -> int:
        """Drop queued background entries (all, or those matching ``text``)."""
        if not self._pending:
            return 0
        kept: deque[QueuedInput] = deque()
        removed = 0
        for item in self._pending:
            if item.background and (text is None or item.text == text):
                if not item.completion.done():
                    item.completion.cancel()
                removed += 1
            else:
                kept.append(item)
        if removed:
            self._pending = kept
            if not self._pending and (self._runner_task is None or self._runner_task.done()):
                self.notify_idle()
        return removed

    def discard_pending(self) -> None:
        """Cancel every waiting input's completion future and drop the queue."""
        while self._pending:
            item = self._pending.popleft()
            if not item.completion.done():
                item.completion.cancel()

    def stop_current_turn(self, *, discard_pending: bool = False) -> None:
        """Cancel the current queued turn; pending inputs stay queued."""
        if discard_pending:
            self.discard_pending()
        task = self._current_task
        if task is not None and not task.done():
            task.cancel()

    async def wait_until_idle(self) -> None:
        """Wait until no operation or queued input remains."""
        while self._is_busy() or self.active:
            await self._idle_event.wait()

    def mark_busy(self) -> None:
        """Clear the idle and not-busy flags before a caller-owned operation starts."""
        self._idle_event.clear()
        self._not_busy_event.clear()

    def notify_idle(self) -> None:
        """Wake waiters once the direct operation finishes (and queue empties)."""
        if not self._is_busy():
            self._not_busy_event.set()
            if not self.active:
                self._idle_event.set()

    async def close(self) -> None:
        """Cancel pending inputs and in-flight tasks, and await their exit."""
        self.discard_pending()
        self._not_busy_event.set()
        current_task = asyncio.current_task()
        background_tasks: list[asyncio.Task[None]] = []
        for task in (self._current_task, self._runner_task):
            if task is not None and task is not current_task and not task.done():
                task.cancel()
                background_tasks.append(task)
        for task in background_tasks:
            try:
                await task
            except BaseException:  # noqa: BLE001 - cancellation is expected
                pass
        self.notify_idle()

    async def _run_batch(
        self,
        batch_entries: tuple[QueuedInput, ...],
        command_batch: bool,
    ) -> Callable[[], None] | None:
        # Consume queue entries at the exact moment the turn starts; if Stop
        # cancels before this task runs, the batch remains pending.
        for expected in batch_entries:
            if self._pending and self._pending[0] is expected:
                self._pending.popleft()
            else:
                break
        return await self._execute_batch(batch_entries, command_batch)

    def _finish_idle_if_drained(self) -> bool:
        """Mark the queue idle before resolving futures when no work remains."""
        if self._pending and not self._is_closed():
            return False
        if self._runner_task is asyncio.current_task():
            self._runner_task = None
        self.notify_idle()
        return True

    async def _drain(self) -> None:
        """Pick the next batch and run it as one cancellable turn."""
        try:
            while self._pending and not self._is_closed():
                # A direct compact()/prompt operation may still be finishing;
                # never start a queued turn on top of it.
                while self._is_busy() and not self._is_closed():
                    self._not_busy_event.clear()
                    if not self._is_busy() or self._is_closed():
                        break
                    await self._not_busy_event.wait()
                if self._is_closed():
                    break
                head_entry = self._pending[0]
                head = head_entry.text
                local_command = self._local_command()
                if not head_entry.background and is_command(head) and local_command is not None:
                    # The frontend owns this command (e.g. desktop's /clear,
                    # /delete-session); remove it before awaiting the hook.
                    self._pending.popleft()
                    try:
                        handled = bool(await local_command(head))
                    except asyncio.CancelledError:
                        drained = self._finish_idle_if_drained()
                        if not head_entry.completion.done():
                            head_entry.completion.cancel()
                        if drained:
                            break
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate UI hook
                        self._notice(f"{type(exc).__name__}: {exc}")
                        handled = True
                    if self._is_closed():
                        self._finish_idle_if_drained()
                        if not head_entry.completion.done():
                            head_entry.completion.set_result(None)
                        break
                    if handled:
                        drained = self._finish_idle_if_drained()
                        if not head_entry.completion.done():
                            head_entry.completion.set_result(None)
                        if drained:
                            break
                        continue
                    # Not a frontend command: restore it so the regular command
                    # turn owns consumption/cancellation atomically.
                    self._pending.appendleft(head_entry)

                if head_entry.background:
                    contiguous_bg: list[QueuedInput] = []
                    for pending_item in self._pending:
                        if not pending_item.background:
                            break
                        contiguous_bg.append(pending_item)
                    batch_entries = tuple(contiguous_bg)
                    command_batch = False
                elif is_command(head):
                    batch_entries = (head_entry,)
                    command_batch = True
                else:
                    contiguous: list[QueuedInput] = []
                    for pending_item in self._pending:
                        if pending_item.background or is_command(pending_item.text):
                            break
                        contiguous.append(pending_item)
                    batch_entries = tuple(contiguous)
                    command_batch = False

                # Each batch runs in its own task so Stop can cancel only that
                # turn while the runner loop (and pending queue) survives.
                turn_task = asyncio.create_task(
                    self._run_batch(batch_entries, command_batch)
                )
                self._current_task = turn_task
                finalize: Callable[[], None] | None = None
                cancelled = False
                try:
                    finalize = await turn_task
                except asyncio.CancelledError:
                    cancelled = True
                finally:
                    if self._current_task is turn_task:
                        self._current_task = None

                drained = self._finish_idle_if_drained()
                if cancelled:
                    for item in batch_entries:
                        if not item.completion.done():
                            item.completion.cancel()
                    if drained or self._is_closed():
                        break
                    continue
                if finalize is not None:
                    finalize()
                if drained:
                    break
        finally:
            if self._runner_task is asyncio.current_task():
                self._runner_task = None
            self.notify_idle()
