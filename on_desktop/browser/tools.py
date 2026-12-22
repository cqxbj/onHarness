"""Built-in browser tools backed by the managed Chromium instance.

The model sees plain text only: snapshots come from Playwright's
``aria_snapshot(mode="ai")`` and expose element references like ``[ref=e12]``.
The single ``browser`` tool dispatches actions onto :class:`BrowserManager`;
nothing here launches a system browser, uses OS input, or depends on an
external service.
"""

from __future__ import annotations

import asyncio
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from typing import Any, Protocol

from on_core import Engine

from .actions import (
    ACTION_NAMES,
    ACTION_PREVIEW_CHARS,
    BROWSER_TOOL_DESCRIPTION,
    BROWSER_TOOL_NAME,
    BROWSER_TOOL_PARAMETERS,
    WAIT_MAX_MS,
    action_is_read_only,
    parse_action,
    validate_browser_args,
)


class BrowserManagerProtocol(Protocol):
    """Minimal runtime contract required by :class:`BrowserToolBackend`."""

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


_ACTION_TIMEOUT_MS = 10_000
_GOTO_TIMEOUT_MS = 15_000
_SNAPSHOT_TIMEOUT_MS = 10_000
_NEW_TAB_LOAD_TIMEOUT_MS = 3_000
_ACTION_SETTLE_S = 0.2
_TAB_DETECT_MAX_WAIT_S = 0.15
_TAB_DETECT_POLL_S = 0.03
_TYPE_TIMEOUT_MAX_MS = 120_000
_EXCEPTION_MAX_CHARS = 400
_CALL_SESSION_ID: ContextVar[str] = ContextVar("browser_call_session_id", default="")
_LEASE_FREE_ACTIONS = frozenset({"tabs_list", "close_browser"})


def _locator_for_ref(page: Any, ref: str) -> Any:
    get_by_ref = getattr(page, "get_by_ref", None)
    if callable(get_by_ref):
        return get_by_ref(ref)
    return page.locator(f"aria-ref={ref}")


_INTERACTIVE_LANDMARK_RE = re.compile(
    r"^\s*(?:-\s*)?(?:heading|navigation|main|banner|dialog|form|alert|status|region)\b",
    re.IGNORECASE,
)

_CARET_TO_END_JS = """(el) => {
    if (el.isContentEditable) {
        const range = document.createRange();
        range.selectNodeContents(el);
        range.collapse(false);
        const selection = window.getSelection();
        if (selection) {
            selection.removeAllRanges();
            selection.addRange(range);
        }
    } else if (typeof el.setSelectionRange === 'function') {
        try {
            const len = typeof el.value === 'string' ? el.value.length : 0;
            el.setSelectionRange(len, len);
        } catch (_) {
            // Input types like email/number reject setSelectionRange.
        }
    }
}"""


def _exception_message(exc: Exception) -> str:
    message = " ".join(str(exc).split())
    if not message:
        return type(exc).__name__
    if len(message) > _EXCEPTION_MAX_CHARS:
        return message[: _EXCEPTION_MAX_CHARS - 3] + "..."
    return message


async def _read_snapshot(page: Any) -> tuple[str, str, str, str]:
    url = str(getattr(page, "url", "") or "")
    try:
        title = str(await page.title() or "")
    except Exception:  # noqa: BLE001 - title is best-effort
        title = ""
    mode = "aria"
    try:
        try:
            snapshot = await page.aria_snapshot(mode="ai", timeout=_SNAPSHOT_TIMEOUT_MS)
        except TypeError:
            # Older Playwright releases may not accept the mode keyword.
            snapshot = await page.aria_snapshot()
    except Exception as exc:  # noqa: BLE001 - fall back to visible text
        try:
            snapshot = await page.inner_text("body", timeout=_SNAPSHOT_TIMEOUT_MS)
        except Exception:  # noqa: BLE001
            raise RuntimeError(f"Could not read page snapshot: {exc}") from exc
        mode = "plain_text_fallback"
    return url, title, str(snapshot or ""), mode


def _line_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _filter_snapshot(
    snapshot: str,
    *,
    interactive_only: bool = False,
    query: str | None = None,
) -> str:
    """Filter snapshot text by interactive elements and/or keyword query."""
    if not snapshot or (not interactive_only and not query):
        return snapshot
    lines = snapshot.splitlines()
    if interactive_only:
        kept: list[str] = []
        ref_indent: int | None = None
        for line in lines:
            indent = _line_indent(line)
            if ref_indent is not None and indent > ref_indent:
                # Keep metadata/options nested under an interactive element
                # (for example link /url and combobox option lines).
                kept.append(line)
                continue
            ref_indent = None
            if "[ref=" in line:
                kept.append(line)
                ref_indent = indent
            elif _INTERACTIVE_LANDMARK_RE.match(line):
                kept.append(line)
        lines = kept
        if not lines:
            return "(no interactive elements or landmarks found)"
    if query:
        needle = query.lower()
        hits = [idx for idx, line in enumerate(lines) if needle in line.lower()]
        if not hits:
            return f'(no snapshot lines matched query "{query}")'
        selected: set[int] = set()
        for idx in hits:
            start = max(0, idx - 2)
            end = min(len(lines), idx + 3)
            selected.update(range(start, end))
        out: list[str] = []
        prev: int | None = None
        for idx in sorted(selected):
            if prev is not None and idx > prev + 1:
                out.append("...")
            out.append(lines[idx])
            prev = idx
        lines = out
    return "\n".join(lines)


def _line_aware_end(text: str, offset: int, max_chars: int) -> int:
    """Prefer ending a snapshot slice at a newline within ``max_chars``."""
    total = len(text)
    end = min(offset + max_chars, total)
    if end >= total or end <= offset:
        return end
    boundary = text.rfind("\n", offset, end)
    if boundary > offset:
        return boundary + 1
    return end


def _format_snapshot(
    url: str,
    title: str,
    snapshot: str,
    *,
    offset: int,
    max_chars: int,
    mode: str = "aria",
    interactive_only: bool = False,
    query: str | None = None,
    preview: bool = False,
) -> str:
    raw_total = len(snapshot)
    if preview and mode == "aria":
        interactive_only = True
    filtered = _filter_snapshot(
        snapshot,
        interactive_only=interactive_only,
        query=query,
    )
    empty_marker = filtered.startswith(
        ("(no interactive elements", "(no snapshot lines matched")
    )
    total = 0 if empty_marker else len(filtered)
    if offset > total:
        raise ValueError(f"offset {offset} is beyond snapshot length {total}")
    end = 0 if empty_marker else _line_aware_end(filtered, offset, max_chars)
    body = (
        filtered
        if empty_marker and offset == 0
        else filtered[offset:end]
    )
    lines = [
        f"URL: {url or '(none)'}",
        f"Title: {title or '(untitled)'}",
    ]
    if mode != "aria":
        lines.append(
            "Snapshot mode: plain_text_fallback (no element refs available)"
        )
    if preview:
        if mode == "aria":
            lines.append("Preview: interactive elements/landmarks only")
    else:
        filter_parts: list[str] = []
        if interactive_only:
            filter_parts.append("interactive_only=true")
        if query:
            filter_parts.append(f'query="{query}"')
        if filter_parts:
            lines.append(f"Filter: {', '.join(filter_parts)}")
    counted = f"{offset}-{end} of {total}"
    if interactive_only or query:
        counted += " filtered"
        if raw_total != total:
            counted += f" ({raw_total} total)"
    lines.append(f"Snapshot characters: {counted}")
    if preview and mode == "aria":
        # ARIA previews are filtered to interactive elements, so the unseen
        # page text is not addressable by an offset. Point at snapshot even
        # when the preview happened to fit or found no interactive elements.
        lines.append("Call snapshot for full page text.")
    elif end < total:
        lines.append(f"Continue with offset={end} for more.")
    lines.append("")
    if not body:
        if total > 0:
            body = "(end of snapshot)"
        elif (url or "").strip().lower() == "about:blank":
            body = "(blank page — call navigate with an http(s) URL first)"
        else:
            body = "(no accessible text or interactive elements)"
    lines.append(body)
    return "\n".join(lines)


def _with_ref_hint(exc: Exception, ref: str) -> RuntimeError:
    """Attach a concise snapshot-refresh hint when a ref interaction fails."""
    message = _exception_message(exc)
    return RuntimeError(
        f"{message}\nTip: element [{ref}] may have changed or disappeared; "
        'call browser(action="snapshot") to refresh element refs.'
    )


async def _page_status(page: Any) -> str:
    url = str(getattr(page, "url", "") or "")
    try:
        title = str(await page.title() or "")
    except Exception:  # noqa: BLE001
        title = ""
    lines = [f"URL: {url or '(none)'}"]
    if title:
        lines.append(f"Title: {title}")
    return "\n".join(lines)


class BrowserToolBackend:
    """Adapter registering built-in browser tools and running their actions."""

    def __init__(
        self,
        manager: BrowserManagerProtocol,
        *,
        settle_seconds: float = _ACTION_SETTLE_S,
        is_session_enabled: Callable[[str], bool] | None = None,
        session_label: Callable[[str], str] | None = None,
        is_feature_enabled: Callable[[], bool] | None = None,
        on_owner_change: Callable[[], None] | None = None,
    ) -> None:
        self._manager = manager
        self._settle_seconds = max(0.0, float(settle_seconds))
        self._is_session_enabled = is_session_enabled
        self._session_label = session_label
        self._is_feature_enabled = is_feature_enabled
        self._on_owner_change = on_owner_change
        self._owner_session_id: str | None = None
        self._hook_engines: weakref.WeakSet[Engine] = weakref.WeakSet()
        self._lock = asyncio.Lock()
        self._handlers: dict[str, Callable[[dict[str, object]], Awaitable[str]]] = {
            "navigate": self._navigate,
            "back": lambda params: self._page_action("back", params),
            "forward": lambda params: self._page_action("forward", params),
            "reload": lambda params: self._page_action("reload", params),
            "tabs_list": lambda params: self._tabs("tabs_list", params),
            "tabs_new": lambda params: self._tabs("tabs_new", params),
            "tabs_select": lambda params: self._tabs("tabs_select", params),
            "tabs_close": lambda params: self._tabs("tabs_close", params),
            "close_browser": self._close,
            "snapshot": self._snapshot,
            "scroll": self._scroll,
            "wait": self._wait,
            "click": self._click,
            "type": self._type_text,
            "press": self._press,
            "hover": self._hover,
            "select": self._select,
        }
        if set(self._handlers) != set(ACTION_NAMES):
            missing = sorted(set(ACTION_NAMES) - set(self._handlers))
            extra = sorted(set(self._handlers) - set(ACTION_NAMES))
            raise RuntimeError(
                f"browser dispatch handlers out of sync (missing={missing}, extra={extra})"
            )

    @property
    def owner_session_id(self) -> str | None:
        """Session ID currently holding the exclusive browser lease, if any."""
        return self._owner_session_id

    def release_owner(self, session_id: str | None = None) -> None:
        """Release the browser lease (for one session or unconditionally)."""
        if session_id is not None and self._owner_session_id != session_id:
            return
        if self._owner_session_id is not None:
            self._owner_session_id = None
            self._notify_owner_change()

    def _notify_owner_change(self) -> None:
        if self._on_owner_change is not None:
            try:
                self._on_owner_change()
            except Exception:  # noqa: BLE001 - UI notification is best-effort
                pass

    @staticmethod
    def _feature_off_message() -> str:
        return (
            "Browser Use is turned off. Ask the user to enable it in the "
            "Browser panel before using the browser, then retry."
        )

    @staticmethod
    def _session_disabled_message() -> str:
        return (
            "Browser Use is disabled for this conversation. "
            "Ask the user to enable the Browser Use chip in the composer, then retry."
        )

    def _conflict_message(self) -> str:
        owner_id = self._owner_session_id
        if owner_id is None:
            return "The built-in browser is currently in use by another conversation."
        label = (
            self._session_label(owner_id)
            if self._session_label is not None
            else owner_id[:8]
        )
        return (
            f"The built-in browser is currently in use by another conversation "
            f"({label}). Wait for that turn to finish before calling browser again."
        )

    def _on_pre_tool_use(self, event: Any) -> str | None:
        if getattr(event, "name", None) != BROWSER_TOOL_NAME:
            return None
        session_id = str(getattr(event, "session_id", "") or "")
        if not session_id:
            return None
        if self._is_feature_enabled is not None and not self._is_feature_enabled():
            return self._feature_off_message()
        if self._is_session_enabled is not None and not self._is_session_enabled(session_id):
            return self._session_disabled_message()
        if self._owner_session_id is not None and self._owner_session_id != session_id:
            return self._conflict_message()
        # Gate only; ownership is taken at dispatch time after core permission
        # checks so plan-denied or unavailable actions never hold the browser.
        _CALL_SESSION_ID.set(session_id)
        return None

    def status_for_session(self, session_id: str) -> str | None:
        """Short host-tool status line for the model's per-turn agent status."""
        if not session_id:
            return None
        feature_off = (
            self._is_feature_enabled is not None and not self._is_feature_enabled()
        )
        if feature_off:
            return "browser: off (enable Browser Use in the Browser panel)"
        if self._is_session_enabled is not None and not self._is_session_enabled(session_id):
            return "browser: off (enable the Browser Use chip in the composer)"
        if self._owner_session_id is not None and self._owner_session_id != session_id:
            label = (
                self._session_label(self._owner_session_id)
                if self._session_label is not None
                else self._owner_session_id[:8]
            )
            return f"browser: in use by '{label}' (wait for its turn to finish)"
        snapshot = getattr(self._manager, "snapshot", None)
        if snapshot is not None:
            if getattr(snapshot, "playwright_available", True) is False:
                return "browser: unavailable (Playwright not installed)"
            if getattr(snapshot, "installing", False):
                return "browser: Chromium downloading"
            if getattr(snapshot, "clearing", False):
                return "browser: clearing data"
            if getattr(snapshot, "installed", True) is False:
                return "browser: Chromium not downloaded (open the Browser panel)"
            if getattr(snapshot, "running", False):
                return "browser: on (Chromium running)"
        return "browser: on (Chromium ready)"

    def _on_turn_or_session_stop(self, event: Any) -> None:
        session_id = str(getattr(event, "session_id", "") or "")
        if session_id:
            self.release_owner(session_id)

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
                    "Chromium is still downloading. Wait for it to finish in the "
                    "Browser panel before retrying."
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
                "in the Browser panel, or call "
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

    async def _finish_action(
        self,
        page: Any,
        *,
        pages_before: int | Sequence[Any],
        detect_tab: bool = True,
    ) -> Any:
        """Sync UI state and follow newly opened/replacing tabs when appropriate."""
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
        if detect_tab and not has_new(pages) and page_live and self._settle_seconds > 0:
            waited = 0.0
            while waited < _TAB_DETECT_MAX_WAIT_S:
                await asyncio.sleep(_TAB_DETECT_POLL_S)
                waited += _TAB_DETECT_POLL_S
                pages = self._live_pages()
                if has_new(pages) or not any(item is page for item in pages):
                    break
        elif has_new(pages):
            # Let BrowserManager's context page listener register the new tab.
            await asyncio.sleep(0.05)
        await self._sync()
        pages = self._live_pages()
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
                        "domcontentloaded", timeout=_NEW_TAB_LOAD_TIMEOUT_MS
                    )
                except Exception:  # noqa: BLE001 - best-effort settle on new tab
                    pass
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
        if not include_snapshot:
            return f"{prefix}\n{await _page_status(page)}"
        if settle and self._settle_seconds > 0:
            await asyncio.sleep(self._settle_seconds)
        try:
            url, title, snapshot, mode = await _read_snapshot(page)
        except Exception as exc:  # noqa: BLE001 - action itself already succeeded
            return f"{prefix}\n{await _page_status(page)}\n(snapshot unavailable: {exc})"
        return (
            f"{prefix}\n"
            + _format_snapshot(
                url,
                title,
                snapshot,
                offset=0,
                max_chars=ACTION_PREVIEW_CHARS,
                mode=mode,
                preview=True,
            )
        )

    # -- navigation -------------------------------------------------------

    async def _navigate(self, params: dict[str, object]) -> str:
        url = str(params["url"])
        new_tab = bool(params["new_tab"])
        async with self._lock:
            if new_tab:
                page = await self._manager.new_tab(url)
                if page is None:
                    raise RuntimeError(
                        self._manager_error() or "Could not open a new browser tab."
                    )
                error = self._manager_error()
                if error:
                    raise RuntimeError(error)
            else:
                page = await self._page()
                try:
                    await page.goto(
                        url, wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"Could not navigate to {url}: {_exception_message(exc)}"
                    ) from exc
                await self._sync()
            page_url, title, snapshot, mode = await _read_snapshot(page)
        return _format_snapshot(
            page_url,
            title,
            snapshot,
            offset=0,
            max_chars=ACTION_PREVIEW_CHARS,
            mode=mode,
            preview=True,
        )

    async def _page_action(self, action: str, params: dict[str, object]) -> str:
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            target = await self._page(launch=False)
            previous_url = str(getattr(target, "url", "") or "")
            response: object = None
            try:
                if action == "back":
                    response = await target.go_back(
                        wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                    )
                elif action == "forward":
                    response = await target.go_forward(
                        wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                    )
                else:
                    await target.reload(
                        wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                    )
            except Exception as exc:
                raise RuntimeError(
                    f"Browser {action} failed: {_exception_message(exc)}"
                ) from exc
            await self._sync()
            current_url = str(getattr(target, "url", "") or "")
            if (
                action in ("back", "forward")
                and response is None
                and current_url == previous_url
            ):
                return f"No {action} history available.\n{await _page_status(target)}"
            return await self._format_action_result(
                f"Browser {action} complete.",
                target,
                include_snapshot=include_snapshot,
            )

    async def _tabs(self, action: str, params: dict[str, object]) -> str:
        async with self._lock:
            await self._sync_active_page()
            if action == "tabs_list":
                pages = tuple(getattr(self._manager, "pages", ()) or ())
                if not pages:
                    return "No built-in browser tabs are open."
                active = getattr(self._manager, "active_page", None)
                lines: list[str] = []
                for index, page in enumerate(pages, start=1):
                    url = str(getattr(page, "url", "") or "")
                    try:
                        title = str(await page.title() or "")
                    except Exception:  # noqa: BLE001
                        title = ""
                    marker = " (active)" if page is active else ""
                    lines.append(
                        f"{index}. {url or '(no url)'} — "
                        f"{title or '(untitled)'}{marker}"
                    )
                return "\n".join(lines)

            if action == "tabs_new":
                url = str(params["url"])
                page = await self._manager.new_tab(url)
                if page is None:
                    raise RuntimeError(
                        self._manager_error() or "Could not open a new browser tab."
                    )
                error = self._manager_error()
                if error:
                    raise RuntimeError(error)
                return await self._format_action_result(
                    "Opened new tab.",
                    page,
                    include_snapshot=bool(params["include_snapshot"]),
                )

            index = int(params["index"])
            pages = tuple(getattr(self._manager, "pages", ()) or ())
            if not pages:
                raise RuntimeError("No built-in browser tabs are open.")
            if index > len(pages):
                raise ValueError(f"index {index} is out of range (1-{len(pages)})")
            if action == "tabs_select":
                activated = await self._manager.activate_tab(index - 1)
                if activated is False:
                    raise RuntimeError(f"Tab {index} is no longer open.")
                live = self._live_pages()
                page = (
                    self._manager.active_page
                    or (live[index - 1] if index <= len(live) else None)
                )
                if page is None:
                    raise RuntimeError(f"Tab {index} is no longer open.")
                return await self._format_action_result(
                    f"Selected tab {index}.",
                    page,
                    include_snapshot=bool(params["include_snapshot"]),
                )
            closed = await self._manager.close_tab(index - 1)
            if closed is False:
                raise RuntimeError(
                    f"Tab {index} could not be closed or is no longer open."
                )
            return f"Closed tab {index}."

    async def _close(self, _params: dict[str, object]) -> str:
        async with self._lock:
            snapshot = getattr(self._manager, "snapshot", None)
            was_running = bool(
                self._live_pages() or getattr(snapshot, "running", False)
            )
            await self._manager.close_browser()
            if not was_running:
                return "The built-in browser is already closed."
            return "Closed the built-in browser (profile kept intact)."

    # -- snapshots / scrolling / waiting ----------------------------------

    async def _snapshot(self, params: dict[str, object]) -> str:
        offset = int(params["offset"])
        max_chars = int(params["max_chars"])
        interactive_only = bool(params["interactive_only"])
        raw_query = params.get("query")
        query = str(raw_query) if raw_query is not None else None
        async with self._lock:
            page = await self._page(launch=False)
            url, title, snapshot, mode = await _read_snapshot(page)
        return _format_snapshot(
            url,
            title,
            snapshot,
            offset=offset,
            max_chars=max_chars,
            mode=mode,
            interactive_only=interactive_only,
            query=query,
        )

    async def _scroll(self, params: dict[str, object]) -> str:
        async with self._lock:
            page = await self._page(launch=False)
            if "ref" in params:
                ref = str(params["ref"])
                locator = _locator_for_ref(page, ref)
                try:
                    await locator.scroll_into_view_if_needed(
                        timeout=_ACTION_TIMEOUT_MS
                    )
                except Exception as exc:
                    raise _with_ref_hint(exc, ref) from exc
                return f"Scrolled [{ref}] into view."
            direction = str(params["direction"])
            amount = int(params["amount"])
            delta = 0
            if direction == "down":
                delta = amount
            elif direction == "up":
                delta = -amount
            try:
                result = await page.evaluate(
                    """(spec) => {
                        const height = Math.max(
                            document.documentElement.scrollHeight,
                            document.body ? document.body.scrollHeight : 0
                        );
                        const viewport = window.innerHeight || 0;
                        const before = window.scrollY;
                        if (spec.direction === 'top') {
                            window.scrollTo({top: 0, behavior: 'instant'});
                        } else if (spec.direction === 'bottom') {
                            window.scrollTo({top: height, behavior: 'instant'});
                        } else {
                            window.scrollBy({
                                top: spec.delta * viewport,
                                behavior: 'instant'
                            });
                        }
                        return {
                            before,
                            y: window.scrollY,
                            height,
                            viewport
                        };
                    }""",
                    {"direction": direction, "delta": delta},
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Could not scroll page: {_exception_message(exc)}"
                ) from exc
            current_y = int(result.get("y", 0)) if isinstance(result, Mapping) else 0
            height = int(result.get("height", 0)) if isinstance(result, Mapping) else 0
            viewport = int(result.get("viewport", 0)) if isinstance(result, Mapping) else 0
            raw_before = result.get("before") if isinstance(result, Mapping) else None
            before = (
                int(raw_before)
                if isinstance(raw_before, (int, float)) and not isinstance(raw_before, bool)
                else None
            )
            at_top = current_y <= 0
            at_bottom = height > 0 and viewport > 0 and current_y + viewport >= height - 1
            edge = "top" if at_top else ("bottom" if at_bottom else "")
            state = f"y={current_y}, page height={height}"
            if viewport:
                state += f", viewport={viewport}"
            if direction in ("up", "down"):
                label = (
                    f"Scrolled {direction} {amount} viewport"
                    f"{'s' if amount != 1 else ''}"
                )
                if before is not None and before == current_y:
                    if at_top:
                        return f"{label}: no movement (already at top; {state})."
                    if at_bottom:
                        return f"{label}: no movement (already at bottom; {state})."
                    return (
                        f"{label}: no movement ({state}). The page body did not "
                        "scroll; content may scroll in an inner pane or the page "
                        "is already at its edge. Try scrolling a [ref] into view "
                        "or call snapshot."
                    )
                suffix = f", {edge}" if edge else ""
                return f"{label} ({state}{suffix})."
            if before is not None and before == current_y:
                if direction == "top" and at_top:
                    return f"Scrolled to top: already at top ({state})."
                if direction == "bottom" and at_bottom:
                    return f"Scrolled to bottom: already at bottom ({state})."
            suffix = f", {edge}" if edge else ""
            return f"Scrolled to {direction} ({state}{suffix})."

    async def _wait(self, params: dict[str, object]) -> str:
        timeout_ms = int(params["timeout_ms"])
        raw_text = params.get("text")
        raw_ref = params.get("ref")
        raw_url = params.get("url_contains")
        raw_load = params.get("load_state")
        raw_state = params.get("state")
        async with self._lock:
            page = await self._page(launch=False)
            if raw_text is not None:
                text = str(raw_text)
                try:
                    locator = page.get_by_text(text, exact=False)
                    # Prefer a visible match over a hidden duplicate earlier
                    # in DOM order (templates, closed modals, responsive UIs).
                    filter_visible = getattr(locator, "filter", None)
                    if callable(filter_visible):
                        try:
                            locator = filter_visible(visible=True)
                        except TypeError:
                            pass
                    first = getattr(locator, "first", locator)
                    await first.wait_for(state="visible", timeout=timeout_ms)
                except Exception as exc:
                    raise RuntimeError(
                        f"Text {text!r} did not become visible: "
                        f"{_exception_message(exc)}"
                    ) from exc
                return f"Found text {text!r}."
            if raw_ref is not None:
                ref = str(raw_ref)
                state = str(raw_state) if raw_state is not None else "visible"
                try:
                    await _locator_for_ref(page, ref).wait_for(
                        state=state, timeout=timeout_ms
                    )
                except Exception as exc:
                    raise _with_ref_hint(exc, ref) from exc
                return f"Element [{ref}] is {state}."
            if raw_url is not None:
                needle = str(raw_url)
                try:
                    await page.wait_for_url(
                        re.compile(re.escape(needle)), timeout=timeout_ms
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"URL did not contain {needle!r}: {_exception_message(exc)}"
                    ) from exc
                return f"URL contains {needle!r}."
            if raw_load is not None:
                load_state = str(raw_load)
                try:
                    await page.wait_for_load_state(
                        load_state, timeout=timeout_ms
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"Load state {load_state!r} not reached: "
                        f"{_exception_message(exc)}"
                    ) from exc
                return f"Reached load state {load_state}."
            await asyncio.sleep(min(timeout_ms, WAIT_MAX_MS) / 1000.0)
            return f"Waited {timeout_ms} ms."

    # -- interactions -----------------------------------------------------

    async def _click(self, params: dict[str, object]) -> str:
        ref = str(params["ref"])
        button = str(params["button"])
        double = bool(params["double"])
        raw_modifiers = params.get("modifiers")
        modifiers = (
            [str(item) for item in raw_modifiers]
            if isinstance(raw_modifiers, list)
            else []
        )
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            page = await self._page(launch=False)
            pages_before = self._live_pages()
            click_kwargs: dict[str, object] = {
                "button": button,
                "click_count": 2 if double else 1,
                "timeout": _ACTION_TIMEOUT_MS,
            }
            if modifiers:
                click_kwargs["modifiers"] = modifiers
            try:
                await _locator_for_ref(page, ref).click(**click_kwargs)
            except Exception as exc:
                raise _with_ref_hint(exc, ref) from exc
            current = await self._finish_action(page, pages_before=pages_before)
            return await self._format_action_result(
                f"Clicked [{ref}].",
                current,
                include_snapshot=include_snapshot,
                settle=True,
            )

    async def _type_text(self, params: dict[str, object]) -> str:
        ref = str(params["ref"])
        text = str(params["text"])
        clear = bool(params["clear"])
        delay_ms = int(params["delay_ms"])
        submit = bool(params["submit"])
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            page = await self._page(launch=False)
            pages_before = self._live_pages()
            locator = _locator_for_ref(page, ref)
            type_timeout_ms = min(
                _TYPE_TIMEOUT_MAX_MS,
                _ACTION_TIMEOUT_MS + max(0, delay_ms) * len(text),
            )
            try:
                if clear and delay_ms == 0:
                    await locator.fill(text, timeout=_ACTION_TIMEOUT_MS)
                else:
                    if clear:
                        await locator.fill("", timeout=_ACTION_TIMEOUT_MS)
                    else:
                        await locator.focus(timeout=_ACTION_TIMEOUT_MS)
                        await locator.evaluate(
                            _CARET_TO_END_JS,
                            timeout=_ACTION_TIMEOUT_MS,
                        )
                    if text:
                        if delay_ms > 0:
                            await locator.press_sequentially(
                                text,
                                delay=delay_ms,
                                timeout=type_timeout_ms,
                            )
                        else:
                            await locator.press_sequentially(
                                text, timeout=type_timeout_ms
                            )
            except Exception as exc:
                raise _with_ref_hint(exc, ref) from exc
            if submit:
                try:
                    await page.keyboard.press("Enter")
                except Exception as exc:
                    raise RuntimeError(
                        f"Could not submit with Enter: {_exception_message(exc)}"
                    ) from exc
            current = await self._finish_action(
                page,
                pages_before=pages_before,
                detect_tab=submit,
            )
            action = (
                f"Typed {len(text)} character"
                f"{'s' if len(text) != 1 else ''} into [{ref}]"
            )
            if submit:
                action += " and submitted"
            return await self._format_action_result(
                f"{action}.",
                current,
                include_snapshot=include_snapshot,
                settle=submit,
            )

    async def _press(self, params: dict[str, object]) -> str:
        key = str(params["key"])
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            page = await self._page(launch=False)
            pages_before = self._live_pages()
            try:
                await page.keyboard.press(key)
            except Exception as exc:
                raise RuntimeError(
                    f"Could not press {key!r}: {_exception_message(exc)}"
                ) from exc
            current = await self._finish_action(page, pages_before=pages_before)
            return await self._format_action_result(
                f"Pressed {key}.",
                current,
                include_snapshot=include_snapshot,
                settle=True,
            )

    async def _hover(self, params: dict[str, object]) -> str:
        ref = str(params["ref"])
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            page = await self._page(launch=False)
            try:
                await _locator_for_ref(page, ref).hover(timeout=_ACTION_TIMEOUT_MS)
            except Exception as exc:
                raise _with_ref_hint(exc, ref) from exc
            await self._sync()
            if include_snapshot:
                return await self._format_action_result(
                    f"Hovered [{ref}].",
                    page,
                    include_snapshot=True,
                    settle=True,
                )
            return f"Hovered [{ref}]."

    async def _select(self, params: dict[str, object]) -> str:
        ref = str(params["ref"])
        by = str(params["by"])
        raw_values = params.get("values")
        if isinstance(raw_values, list):
            options = [str(item) for item in raw_values]
        else:
            options = [str(params["value"])]
        include_snapshot = bool(params["include_snapshot"])
        async with self._lock:
            page = await self._page(launch=False)
            locator = _locator_for_ref(page, ref)
            argument: object = options[0] if len(options) == 1 else options
            try:
                await locator.select_option(**{by: argument}, timeout=_ACTION_TIMEOUT_MS)
            except Exception as exc:
                raise RuntimeError(
                    f"{_exception_message(exc)}\n"
                    f"Tip: select only works on native <select> elements; if "
                    f"[{ref}] is a custom dropdown, click it and then click "
                    "the option's ref from a snapshot."
                ) from exc
            await self._sync()
            count = len(options)
            prefix = (
                f"Selected {count} option{'s' if count != 1 else ''} in [{ref}] "
                f"by {by}."
            )
            if include_snapshot:
                return await self._format_action_result(
                    prefix,
                    page,
                    include_snapshot=True,
                    settle=True,
                )
            return prefix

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

    async def dispatch(self, args: dict[str, object]) -> str:
        """Parse and route one unified ``browser`` tool call to its action."""
        action, params = parse_action(args)
        handler = self._handlers.get(action)
        if handler is None:
            raise ValueError(f"unknown browser action {action!r}")
        session_id = _CALL_SESSION_ID.get()
        acquired = False
        if session_id:
            # Re-check after core permission checks and before any browser
            # operation; a failed/unavailable action must not hold the lease.
            if self._is_feature_enabled is not None and not self._is_feature_enabled():
                raise RuntimeError(self._feature_off_message())
            if (
                self._is_session_enabled is not None
                and not self._is_session_enabled(session_id)
            ):
                raise RuntimeError(self._session_disabled_message())
            owner = self._owner_session_id
            if owner is not None and owner != session_id:
                raise RuntimeError(self._conflict_message())
            if owner is None:
                # Drop stale events accumulated during manual browsing before
                # a new turn begins.
                self._drain_events()
                if action not in _LEASE_FREE_ACTIONS:
                    self._owner_session_id = session_id
                    acquired = True
                    self._notify_owner_change()
        try:
            result = await handler(params)
        except Exception as exc:
            events = self._drain_events()
            if acquired:
                self._owner_session_id = None
                self._notify_owner_change()
            if events:
                try:
                    exc.args = (f"{exc}\n" + "\n".join(events), *exc.args[1:])
                except Exception:  # noqa: BLE001 - preserve original if immutable
                    pass
            raise
        finally:
            if session_id:
                _CALL_SESSION_ID.set("")
        return self._format_with_events(result)

    def register(self, engine: Engine) -> None:
        """Inject the single ``browser`` host tool into ``engine``.

        New sessions only receive the tool schema while Browser Use is enabled
        globally; started sessions keep their creation-time schema unless the
        host explicitly refreshes that conversation on user opt-in. DesktopHost
        owns the per-conversation Browser switch; the pre_tool_use hook below
        gates disabled sessions and enforces the single-session browser lease.
        """
        engine.register_host_tool(
            BROWSER_TOOL_NAME,
            description=BROWSER_TOOL_DESCRIPTION,
            parameters=BROWSER_TOOL_PARAMETERS,
            handler=self.dispatch,
            read_only=action_is_read_only,
            validate=validate_browser_args,
            require_confirmation=False,
            available=self._is_feature_enabled,
            status=self.status_for_session,
        )
        if engine not in self._hook_engines:
            engine.add_hook("pre_tool_use", self._on_pre_tool_use)
            engine.add_hook("stop", self._on_turn_or_session_stop)
            engine.add_hook("session_stop", self._on_turn_or_session_stop)
            self._hook_engines.add(engine)
