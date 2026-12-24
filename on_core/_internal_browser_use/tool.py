"""Built-in browser tool runtime backed by the managed Chromium instance.

The model sees one ``browser`` tool. Action specs, schemas, and per-action
implementations live one-file-per-action under ``actions/``; this module owns
the runtime dispatcher, page settling, and the tool factory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol

from .._internal.actions.tools._base import Tool
from .._internal.state.types import ToolCapability
from .actions import (
    ACTION_HANDLERS,
    ACTION_NAMES,
    ACTION_PREVIEW_CHARS,
    BROWSER_TOOL_DESCRIPTION,
    BROWSER_TOOL_NAME,
    BROWSER_TOOL_PARAMETERS,
    parse_action,
    validate_browser_args,
)
from .settle import (
    POPUP_TARGET_JS,
    SETTLE_INSTALL_JS,
    SETTLE_MAX_MS,
    SETTLE_QUIET_MS,
    SETTLE_WAIT_JS,
)
from .support import (
    ACTION_TIMEOUT_MS,
    NEW_TAB_LOAD_TIMEOUT_MS,
    POPUP_WAIT_S,
    format_snapshot,
    page_status,
    read_snapshot,
)


class BrowserManagerProtocol(Protocol):
    """Minimal runtime contract required by :class:`BrowserToolRuntime`."""

    @property
    def snapshot(self) -> Any: ...

    @property
    def active_page(self) -> Any: ...

    @property
    def pages(self) -> tuple[Any, ...]: ...

    async def ensure_running(self) -> Any: ...

    async def new_tab(self, url: str) -> Any: ...

    async def activate_tab(self, index: int) -> bool | None: ...

    async def close_tab(self, index: int) -> bool | None: ...

    async def close_browser(self) -> None: ...


class BrowserToolRuntime:
    """Action dispatcher for the built-in ``browser`` tool."""

    def __init__(
        self,
        manager: BrowserManagerProtocol,
        *,
        settle_seconds: float | None = None,
        settle_quiet_ms: float | None = None,
        settle_max_ms: float | None = None,
    ) -> None:
        self._manager = manager
        # ``settle_seconds`` is the legacy knob: 0 disables DOM-settle waits
        # (tests); a positive value caps the total wait in seconds. ``None``
        # uses the event-driven defaults (quiet window + hard deadline).
        if settle_seconds is None:
            budget_ms = SETTLE_MAX_MS
        else:
            budget_ms = max(0.0, float(settle_seconds)) * 1000.0
        if settle_max_ms is not None:
            budget_ms = max(0.0, float(settle_max_ms))
        self._settle_max_ms = budget_ms
        quiet_ms = (
            SETTLE_QUIET_MS
            if settle_quiet_ms is None
            else max(0.0, float(settle_quiet_ms))
        )
        self._settle_quiet_ms = min(quiet_ms, budget_ms) if budget_ms > 0 else 0.0
        self._settle_enabled = budget_ms > 0.0
        self._settle_note = ""
        self._lock = asyncio.Lock()
        self._handlers: dict[str, Callable[[dict[str, object]], Awaitable[str]]] = {
            name: (lambda params, handler=handler: handler(self, params))
            for name, handler in ACTION_HANDLERS.items()
        }
        if set(self._handlers) != set(ACTION_NAMES):
            missing = sorted(set(ACTION_NAMES) - set(self._handlers))
            extra = sorted(set(self._handlers) - set(ACTION_NAMES))
            raise RuntimeError(
                f"browser dispatch handlers out of sync (missing={missing}, extra={extra})"
            )

    def status_line(self) -> str:
        """Short runtime status line injected into the browser session prompt."""
        snapshot = getattr(self._manager, "snapshot", None)
        if snapshot is not None:
            if getattr(snapshot, "playwright_available", True) is False:
                return "browser: unavailable (Playwright not installed)"
            if getattr(snapshot, "installing", False):
                return "browser: Chromium downloading"
            if getattr(snapshot, "clearing", False):
                return "browser: clearing data"
            if getattr(snapshot, "installed", True) is False:
                return "browser: Chromium not downloaded (open Browser Use)"
            if getattr(snapshot, "running", False):
                tabs = tuple(getattr(snapshot, "tabs", ()) or ())
                count = len(tabs)
                suffix = f" ({count} tab{'s' if count != 1 else ''})" if count else ""
                return f"browser: running{suffix}"
        return "browser: ready"

    # -- lifecycle helpers ------------------------------------------------

    def _manager_error(self) -> str:
        snapshot = getattr(self._manager, "snapshot", None)
        error = getattr(snapshot, "error", "") if snapshot is not None else ""
        return str(error or "")

    async def _page(self, *, launch: bool = True) -> Any:
        snapshot = getattr(self._manager, "snapshot", None)
        if snapshot is not None:
            if getattr(snapshot, "installing", False):
                raise RuntimeError(
                    "Chromium is still downloading. Wait for it to finish in "
                    "Browser Use before retrying."
                )
            if getattr(snapshot, "clearing", False):
                raise RuntimeError(
                    "Browser data is being cleared. Wait for it to finish before retrying."
                )
        if not launch and not self._live_pages():
            error = self._manager_error()
            if error:
                raise RuntimeError(error)
            raise RuntimeError(
                "The built-in browser is not running. Ask the user to open it "
                "in Browser Use, or call "
                'browser(action="navigate", url="https://...") to open a page first.'
            )
        page = await self._manager.ensure_running()
        if page is None:
            raise RuntimeError(
                self._manager_error() or "The built-in browser is not available."
            )
        return page

    async def _sync(self) -> None:
        sync = getattr(self._manager, "sync_tabs", None)
        if callable(sync):
            try:
                await sync()
            except Exception:  # noqa: BLE001 - UI sync is best-effort
                pass

    async def _sync_active_page(self) -> None:
        sync = getattr(self._manager, "sync_active_page", None)
        if callable(sync):
            try:
                await sync()
            except Exception:  # noqa: BLE001 - visibility probe is best-effort
                pass

    def _live_pages(self) -> tuple[Any, ...]:
        try:
            return tuple(self._manager.pages or ())
        except Exception:  # noqa: BLE001
            return ()

    def _watch_new_pages(self) -> Any:
        """Return a new-page watcher when the manager supports one."""
        watch = getattr(self._manager, "watch_new_pages", None)
        if not callable(watch):
            return None
        try:
            return watch()
        except Exception:  # noqa: BLE001 - optional manager capability
            return None

    @staticmethod
    def _close_watch(watch: Any) -> None:
        close = getattr(watch, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - watcher teardown is best-effort
                pass

    async def _may_open_popup(self, locator: Any) -> bool:
        """Check whether the target element is likely to open a new tab."""
        evaluate = getattr(locator, "evaluate", None)
        if not callable(evaluate):
            return False
        try:
            return bool(await evaluate(POPUP_TARGET_JS, timeout=ACTION_TIMEOUT_MS))
        except Exception:  # noqa: BLE001 - prediction is best-effort
            return False

    async def _wait_watch(self, watch: Any, timeout: float) -> Any:
        wait = getattr(watch, "wait", None)
        if callable(wait):
            try:
                return await wait(timeout)
            except Exception:  # noqa: BLE001 - watcher wait is best-effort
                pass
        return getattr(watch, "page", None)

    @staticmethod
    def _is_settle_result(result: Any) -> bool:
        return isinstance(result, Mapping) and result.get("__onh_settle") is True

    def _remember_settle(self, result: Any) -> None:
        if self._is_settle_result(result) and result.get("loading") is True:
            self._settle_note = (
                "Note: the page was still loading when this preview was taken; "
                "use wait with text/url_contains/load_state only if the next "
                "step needs content that is still missing."
            )

    @staticmethod
    def _is_navigation_error(exc: BaseException) -> bool:
        message = str(exc).lower()
        return any(
            token in message
            for token in (
                "execution context was destroyed",
                "frame was detached",
                "navigat",
            )
        )

    async def _evaluate_with_timeout(
        self,
        evaluate: Callable[..., Awaitable[Any]],
        script: str,
        arg: Any,
        timeout_s: float,
    ) -> tuple[Any, bool]:
        """Run an in-page probe; return ``(result, navigated)``."""
        try:
            awaitable = evaluate(script) if arg is None else evaluate(script, arg)
            result = await asyncio.wait_for(awaitable, timeout=timeout_s)
            return result, False
        except asyncio.TimeoutError:
            return None, False
        except Exception as exc:  # noqa: BLE001 - settle is best-effort
            return None, self._is_navigation_error(exc)

    async def _wait_after_navigation(self, page: Any) -> None:
        wait_load = getattr(page, "wait_for_load_state", None)
        if callable(wait_load):
            try:
                await asyncio.wait_for(
                    wait_load(
                        "domcontentloaded", timeout=NEW_TAB_LOAD_TIMEOUT_MS
                    ),
                    timeout=NEW_TAB_LOAD_TIMEOUT_MS / 1000.0 + 0.5,
                )
            except Exception:  # noqa: BLE001 - best-effort load wait
                pass
        await asyncio.sleep(0)

    async def _settle_page(self, page: Any) -> None:
        """Wait until the page's DOM stops changing, bounded by a deadline.

        Uses the in-page ``MutationObserver`` probe installed by
        ``BrowserManager`` (plus an on-demand install for older documents).
        Pages that cannot run the probe (fakes, closed targets) return
        immediately instead of sleeping a fixed interval.
        """
        if not self._settle_enabled:
            return
        evaluate = getattr(page, "evaluate", None)
        if not callable(evaluate):
            return
        options = {"quietMs": self._settle_quiet_ms, "maxMs": self._settle_max_ms}
        timeout_s = self._settle_max_ms / 1000.0 + 1.5
        result, navigated = await self._evaluate_with_timeout(
            evaluate, SETTLE_WAIT_JS, options, timeout_s
        )
        if result is None and navigated:
            # A navigation replaced the document mid-probe: wait for the real
            # new page, then re-arm the quiet window on its DOM.
            await self._wait_after_navigation(page)
            result, _ = await self._evaluate_with_timeout(
                evaluate, SETTLE_WAIT_JS, options, timeout_s
            )
        if self._is_settle_result(result):
            self._remember_settle(result)
            return
        if isinstance(result, Mapping) and result.get("__onh_settle") is False:
            # Document predates the init script: install once, then re-probe.
            installed, _ = await self._evaluate_with_timeout(
                evaluate, SETTLE_INSTALL_JS, None, 1.5
            )
            if installed is True:
                result, navigated = await self._evaluate_with_timeout(
                    evaluate, SETTLE_WAIT_JS, options, timeout_s
                )
                if result is None and navigated:
                    await self._wait_after_navigation(page)
                    result, _ = await self._evaluate_with_timeout(
                        evaluate, SETTLE_WAIT_JS, options, timeout_s
                    )
                self._remember_settle(result)

    async def _settle_action_page(self, page: Any, watch: Any) -> None:
        """Settle the DOM, but wake immediately if a new page opens."""
        if watch is None or not callable(getattr(watch, "wait", None)):
            await self._settle_page(page)
            return
        settle_task = asyncio.ensure_future(self._settle_page(page))
        watch_task = asyncio.ensure_future(
            self._wait_watch(
                watch, self._settle_max_ms / 1000.0 + POPUP_WAIT_S + 0.5
            )
        )
        tasks = {settle_task, watch_task}
        try:
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                try:
                    task.result()
                except Exception:  # noqa: BLE001 - settle/watch are best-effort
                    pass
        except asyncio.CancelledError:
            for task in tasks:
                task.cancel()
            raise

    async def _finish_action(
        self,
        page: Any,
        *,
        pages_before: int | Sequence[Any],
        detect_tab: bool = True,
        watch: Any = None,
        popup_expected: bool = False,
        settle: bool = False,
    ) -> Any:
        """Sync UI state and follow newly opened/replacing tabs when appropriate.

        Replaces fixed sleeps with event-driven waits: the new-page watcher
        wakes on context ``"page"`` events, and ``settle=True`` waits for
        DOM quiescence through the in-page ``MutationObserver`` probe.
        """
        if isinstance(pages_before, int):
            known_ids: set[int] | None = None
            count_before = pages_before
        else:
            known_ids = {id(item) for item in pages_before}
            count_before = len(known_ids)

        def has_new(pages: tuple[Any, ...]) -> bool:
            if known_ids is not None:
                return any(id(item) not in known_ids for item in pages)
            return len(pages) > count_before

        pages = self._live_pages()
        page_live = any(item is page for item in pages)
        if detect_tab and page_live and not has_new(pages):
            if settle and self._settle_enabled:
                await self._settle_action_page(page, watch)
            elif watch is not None and popup_expected:
                await self._wait_watch(watch, POPUP_WAIT_S)
            if (
                popup_expected
                and watch is not None
                and getattr(watch, "page", None) is None
                and settle
                and self._settle_enabled
            ):
                # Links may show no DOM change before the browser emits the
                # popup event; give that event one bounded window.
                await self._wait_watch(watch, POPUP_WAIT_S)

        watch_page = getattr(watch, "page", None) if watch is not None else None
        if watch_page is not None or has_new(self._live_pages()):
            # Let pending context listeners finish registering the new tab.
            await asyncio.sleep(0)
        await self._sync()

        pages = self._live_pages()
        if watch_page is not None and not any(item is watch_page for item in pages):
            pages = (*pages, watch_page)
        page_live = any(item is page for item in pages)
        if pages and (has_new(pages) or not page_live):
            active = self._manager.active_page
            target = (
                active
                if active is not None and active is not page and active in pages
                else pages[-1]
            )
            wait_load = getattr(target, "wait_for_load_state", None)
            if callable(wait_load):
                try:
                    await wait_load(
                        "domcontentloaded", timeout=NEW_TAB_LOAD_TIMEOUT_MS
                    )
                except Exception:  # noqa: BLE001 - best-effort settle on new tab
                    pass
            if settle and target is not page:
                await self._settle_page(target)
            return target
        return page

    async def _format_action_result(
        self,
        prefix: str,
        page: Any,
        *,
        include_snapshot: bool,
        settle: bool = False,
    ) -> str:
        """Append page status or a fresh bounded snapshot after an action."""
        if settle:
            await self._settle_page(page)
        if not include_snapshot:
            self._settle_note = ""
            return f"{prefix}\n{await page_status(page)}"
        note = self._settle_note
        self._settle_note = ""
        header = f"{prefix}\n{note}" if note else prefix
        try:
            url, title, snapshot, mode = await read_snapshot(page)
        except Exception as exc:  # noqa: BLE001 - action itself already succeeded
            return f"{header}\n{await page_status(page)}\n(snapshot unavailable: {exc})"
        return (
            f"{header}\n"
            + format_snapshot(
                url,
                title,
                snapshot,
                offset=0,
                max_chars=ACTION_PREVIEW_CHARS,
                mode=mode,
                preview=True,
            )
        )

    # -- unified dispatch / registration ---------------------------------

    def _drain_events(self) -> tuple[str, ...]:
        consume = getattr(self._manager, "consume_events", None)
        if not callable(consume):
            return ()
        return tuple(str(item) for item in (consume() or ()) if item)

    def _format_with_events(self, result: str) -> str:
        events = self._drain_events()
        if not events:
            return result
        return "\n".join(events) + "\n\n" + result

    async def dispatch(self, args: Mapping[str, object]) -> str:
        """Parse and route one unified ``browser`` tool call to its action."""
        self._settle_note = ""
        action, params = parse_action(args)
        handler = self._handlers.get(action)
        if handler is None:
            raise ValueError(f"unknown browser action {action!r}")
        try:
            result = await handler(params)
        except Exception as exc:
            events = self._drain_events()
            if events:
                try:
                    exc.args = (f"{exc}\n" + "\n".join(events), *exc.args[1:])
                except Exception:  # noqa: BLE001 - preserve original if immutable
                    pass
            raise
        return self._format_with_events(result)


def make_browser_tool(runtime: BrowserToolRuntime) -> Tool:
    """Build the single model-facing browser tool bound to ``runtime``."""

    async def invoke(**arguments: object) -> str:
        return await runtime.dispatch(arguments)

    return Tool(
        name=BROWSER_TOOL_NAME,
        description=BROWSER_TOOL_DESCRIPTION,
        parameters=BROWSER_TOOL_PARAMETERS,
        func=invoke,
        capability=ToolCapability.BROWSER,
        validate_args=validate_browser_args,
    )
