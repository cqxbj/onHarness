"""Managed Playwright Chromium controller for onHarness.

Owns the complete lifecycle of a dedicated, isolated Chromium runtime under the
app's config directory (``.on-harness/`` in a checkout, ``~/.on-harness/`` in
packaged builds):

- ``<config_dir>/browsers/`` — Chromium binary downloaded on demand via
  Playwright's bundled driver (``--no-shell chromium``). Never falls back to or
  switches to system Chrome/Edge.
- ``<config_dir>/browser-profile/`` — Persistent Chromium user data directory
  (cache, cookies including ``HttpOnly``, ``localStorage``, IndexedDB,
  sessions). Wiping this directory gives a complete, zero-residue reset.

Key reliability guarantees:
- ``_op_lock`` guards only browser start/stop/wipe transitions, never slow
  network navigation (``page.goto``), so Close and Clear stay responsive even
  while a slow site is loading.
- Playwright teardown (``context.close`` / ``playwright.stop``) uses bounded
  timeouts so a hung renderer or ``beforeunload`` dialog can never wedge the
  Clear button or app shutdown.
- Disk size calculation runs off the event loop in worker threads, never
  stalling Flet UI frames when caches grow large.
- On macOS, closing the last Chromium window via the red close button or ⌘W
  automatically tears down the windowless Dock process and updates UI state.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .settle import SETTLE_INSTALL_JS
from .state import BrowserStatusState, BrowserTabState
from .urls import (
    DEFAULT_BROWSER_URL,
    format_bytes,
    normalize_browser_url,
)

__all__ = [
    "BrowserManager",
    "ChromiumDescriptor",
    "DEFAULT_BROWSER_URL",
    "NewPageWatcher",
    "chromium_descriptor",
    "find_installed_chromium",
    "format_bytes",
    "normalize_browser_url",
    "playwright_available",
]

_PERCENT_RE = re.compile(r"(\d{1,3})%")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")

_GOTO_TIMEOUT_MS = 15_000
_TEARDOWN_TIMEOUT_S = 5.0
_LAST_WINDOW_GRACE_S = 0.15
_VISIBILITY_PROBE_TIMEOUT_S = 0.25

_CHROMIUM_REL_EXECUTABLES: tuple[tuple[str, ...], ...] = (
    (
        "chrome-mac-arm64",
        "Google Chrome for Testing.app",
        "Contents",
        "MacOS",
        "Google Chrome for Testing",
    ),
    (
        "chrome-mac-x64",
        "Google Chrome for Testing.app",
        "Contents",
        "MacOS",
        "Google Chrome for Testing",
    ),
    ("chrome-win64", "chrome.exe"),
    ("chrome-linux64", "chrome"),
    ("chrome-linux-arm64", "chrome"),
)


@dataclass(frozen=True)
class ChromiumDescriptor:
    """Expected Chromium revision and version for the installed Playwright."""

    revision: str
    version: str
    node_executable: Path
    cli_script: Path


def playwright_available() -> bool:
    """Whether the ``playwright`` package and driver are importable."""
    return chromium_descriptor() is not None


def chromium_descriptor() -> ChromiumDescriptor | None:
    """Inspect Playwright's bundled ``browsers.json`` without spawning Node."""
    try:
        import playwright._impl._driver as driver_mod
    except ImportError:
        return None
    try:
        node_str, cli_str = driver_mod.compute_driver_executable()
    except Exception:  # noqa: BLE001 - defensive for partial installs
        return None
    node_path = Path(node_str)
    cli_path = Path(cli_str)
    browsers_json = cli_path.parent / "browsers.json"
    if not browsers_json.is_file():
        return None
    try:
        payload = json.loads(browsers_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    for entry in payload.get("browsers", []):
        if entry.get("name") == "chromium":
            revision = str(entry.get("revision") or "").strip()
            version = str(entry.get("browserVersion") or "").strip()
            if revision:
                return ChromiumDescriptor(
                    revision=revision,
                    version=version,
                    node_executable=node_path,
                    cli_script=cli_path,
                )
    return None


def find_installed_chromium(
    browsers_dir: Path,
    descriptor: ChromiumDescriptor | None = None,
) -> Path | None:
    """Return the managed Chromium executable if installation completed cleanly."""
    desc = descriptor or chromium_descriptor()
    if desc is None:
        return None
    install_dir = browsers_dir / f"chromium-{desc.revision}"
    if not (install_dir / "INSTALLATION_COMPLETE").is_file():
        return None
    for rel_parts in _CHROMIUM_REL_EXECUTABLES:
        candidate = install_dir.joinpath(*rel_parts)
        if candidate.is_file():
            return candidate
    return None


def _dir_size_bytes(path: Path) -> int:
    """Sum regular file sizes under ``path`` without following symlinks."""
    if not path.exists():
        return 0
    total = 0
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _clean_line(raw: str) -> str:
    return _ANSI_RE.sub("", raw).strip()


def _short_error(exc: Exception, limit: int = 300) -> str:
    message = " ".join(str(exc).split())
    if not message:
        return type(exc).__name__
    if len(message) > limit:
        return message[: limit - 3] + "..."
    return message


class NewPageWatcher:
    """Event-driven tracker for tabs opened after an action starts.

    Woken by ``BrowserManager`` when Playwright reports a context ``"page"``
    event, so tool dispatch can follow the new tab immediately instead of
    polling ``context.pages`` on a timer.
    """

    __slots__ = ("_known_ids", "_pages", "_event", "_closed", "_on_close")

    def __init__(self, known_ids: set[int]) -> None:
        self._known_ids = known_ids
        self._pages: list[Any] = []
        self._event = asyncio.Event()
        self._closed = False
        self._on_close: Callable[[], None] | None = None

    def notify(self, page: Any) -> None:
        if self._closed or id(page) in self._known_ids:
            return
        if any(existing is page for existing in self._pages):
            return
        self._pages.append(page)
        self._event.set()

    @property
    def page(self) -> Any:
        return self._pages[0] if self._pages else None

    async def wait(self, timeout: float) -> Any:
        """Wait up to ``timeout`` seconds for a new page; return it or None."""
        if not self._pages and not self._closed and timeout > 0:
            try:
                await asyncio.wait_for(self._event.wait(), timeout)
            except (asyncio.TimeoutError, TimeoutError):
                pass
        return self.page

    def close(self) -> None:
        self._closed = True
        self._pages.clear()
        callback = self._on_close
        self._on_close = None
        if callback is not None:
            callback()


class BrowserManager:
    """Imperative lifecycle controller for the managed Chromium browser."""

    def __init__(
        self,
        config_dir: Path,
        *,
        on_change: Callable[[BrowserStatusState], None] | None = None,
        descriptor_provider: Callable[[], ChromiumDescriptor | None] = (chromium_descriptor),
        playwright_factory: Callable[[], Any] | None = None,
        teardown_timeout: float = _TEARDOWN_TIMEOUT_S,
        last_window_grace: float = _LAST_WINDOW_GRACE_S,
    ) -> None:
        self.config_dir = config_dir
        self.browsers_dir = config_dir / "browsers"
        self.profile_dir = config_dir / "browser-profile"
        self._on_change = on_change
        self._descriptor_provider = descriptor_provider
        self._playwright_factory = playwright_factory
        self._teardown_timeout = teardown_timeout
        self._last_window_grace = last_window_grace

        self._playwright: Any = None
        self._context: Any = None
        self._active_page: Any = None
        self._page_order: list[Any] = []
        self._page_titles: dict[int, str] = {}
        self._attached_pages: set[int] = set()
        self._recent_events: list[str] = []
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._install_proc: asyncio.subprocess.Process | None = None
        self._install_cancelled = False
        self._sync_in_flight = False
        self._sync_pending = False
        self._sync_lock = asyncio.Lock()
        self._lifecycle = 0
        self._storage_refresh: asyncio.Task[Any] | None = None
        self._op_lock = asyncio.Lock()
        self._closing = False
        self._page_watchers: list[NewPageWatcher] = []

        desc = self._descriptor_provider()
        installed = find_installed_chromium(self.browsers_dir, desc) is not None
        self._snapshot = BrowserStatusState(
            installed=installed,
            chromium_version=desc.version if desc else "",
            current_url=DEFAULT_BROWSER_URL,
            browsers_dir=str(self.browsers_dir),
            profile_dir=str(self.profile_dir),
            playwright_available=desc is not None,
        )

    # -- public inspection / AI attachment surface -----------------------

    @property
    def snapshot(self) -> BrowserStatusState:
        return self._snapshot

    @property
    def context(self) -> Any:
        """Live Playwright ``BrowserContext`` backing the built-in browser."""
        return self._context

    @property
    def active_page(self) -> Any:
        """Currently active Playwright ``Page`` backing browser tool actions."""
        return self._active_page

    @property
    def pages(self) -> tuple[Any, ...]:
        """All currently open Playwright ``Page`` handles."""
        if self._context is None:
            return ()
        try:
            return tuple(p for p in self._context.pages if not p.is_closed())
        except Exception:  # noqa: BLE001 - context may be closing
            return ()

    async def sync_tabs(self) -> None:
        """Refresh the public snapshot from the live pages (tool actions)."""
        await self._sync_tabs()

    async def sync_active_page(self) -> None:
        """Align the cached active page with the visible Chromium tab.

        Users can switch tabs in Chromium's native tab strip without going
        through :meth:`activate_tab`. Probing ``document.visibilityState`` per
        page (with a tight timeout and hidden-window fallback) keeps tool
        actions pointed at the tab the user is actually looking at.
        """
        live = self.pages
        if not live:
            self._active_page = None
            return
        if len(live) == 1:
            self._active_page = live[0]
            return

        async def _is_visible(candidate: Any) -> bool:
            try:
                state = await asyncio.wait_for(
                    candidate.evaluate("() => document.visibilityState"),
                    timeout=_VISIBILITY_PROBE_TIMEOUT_S,
                )
            except Exception:  # noqa: BLE001 - navigation/closed page
                return False
            return str(state or "").strip().lower() == "visible"

        flags = await asyncio.gather(*(_is_visible(page) for page in live))
        visible = [page for page, flag in zip(live, flags) if flag]
        if len(visible) == 1:
            self._active_page = visible[0]
        elif not any(self._active_page is page for page in live):
            self._active_page = live[-1]

    def watch_new_pages(self) -> NewPageWatcher:
        """Watch for pages opened by the next browser action.

        The returned watcher is notified from the context ``"page"`` event
        (including ``window.open`` / ``target=_blank`` popups). Callers should
        ``close()`` it once the action settles.
        """
        watcher = NewPageWatcher({id(page) for page in self.pages})
        watchers = self._page_watchers

        def _detach() -> None:
            if watcher in watchers:
                watchers.remove(watcher)

        watcher._on_close = _detach  # noqa: SLF001 - package-internal wiring
        watchers.append(watcher)
        return watcher

    def _notify_page_watchers(self, page: Any) -> None:
        for watcher in self._page_watchers:
            if not watcher._closed:  # noqa: SLF001 - package-internal watcher
                watcher.notify(page)
        self._page_watchers[:] = [
            watcher for watcher in self._page_watchers if not watcher._closed  # noqa: SLF001
        ]

    def consume_events(self) -> tuple[str, ...]:
        """Return and clear pending dialog/download notices for tool output."""
        if not self._recent_events:
            return ()
        events = tuple(self._recent_events)
        self._recent_events.clear()
        return events

    def _record_event(self, text: str, *, notify: bool = True) -> None:
        cleaned = " ".join(text.split())
        if not cleaned:
            return
        if cleaned in self._recent_events:
            return
        self._recent_events.append(cleaned)
        if len(self._recent_events) > 10:
            del self._recent_events[:-10]
        if notify and not self._closing:
            self._emit(notice=cleaned, notice_kind="warning")

    def set_listener(self, on_change: Callable[[BrowserStatusState], None] | None) -> None:
        self._on_change = on_change

    def _emit(self, **changes: Any) -> BrowserStatusState:
        updated = replace(self._snapshot, **changes)
        if updated == self._snapshot:
            return self._snapshot
        self._snapshot = updated
        if self._on_change is not None:
            self._on_change(updated)
        return updated

    def _spawn_bg(self, coro: Any) -> asyncio.Task[Any] | None:
        """Track background tasks so Python never GCs them mid-flight."""
        try:
            task: asyncio.Task[Any] = asyncio.create_task(coro)
        except RuntimeError:
            # No running loop (e.g. synchronous test setup): close coro cleanly.
            if hasattr(coro, "close"):
                coro.close()
            return None
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def _context_is_alive(self) -> bool:
        ctx = self._context
        if ctx is None:
            return False
        browser = getattr(ctx, "browser", None)
        if browser is not None:
            is_connected = getattr(browser, "is_connected", None)
            if callable(is_connected):
                try:
                    if not is_connected():
                        return False
                except Exception:  # noqa: BLE001
                    return False
        return True

    def refresh_status(self) -> BrowserStatusState:
        """Fast non-blocking status check; schedules async disk-usage refresh."""
        desc = self._descriptor_provider()
        installed = find_installed_chromium(self.browsers_dir, desc) is not None
        running = self._snapshot.running
        tabs = self._snapshot.tabs
        navigating = self._snapshot.navigating
        if self._context is not None and not self._context_is_alive():
            self._context = None
            self._active_page = None
            self._page_titles.clear()
            self._attached_pages.clear()
            self._page_order.clear()
            self._clear_page_watchers()
            running = False
            tabs = ()
            navigating = False
            if not self._closing:
                self._spawn_bg(self._handle_external_close())
        elif (
            self._context is not None
            and not self.pages
            and not self._op_lock.locked()
            and not self._closing
        ):
            self._spawn_bg(self._close_when_no_pages())

        snap = self._emit(
            installed=installed,
            running=running,
            navigating=navigating,
            tabs=tabs,
            chromium_version=desc.version if desc else "",
            playwright_available=desc is not None,
        )
        if not self._closing and (
            self._storage_refresh is None or self._storage_refresh.done()
        ):
            self._storage_refresh = self._spawn_bg(self.refresh_storage_sizes())
        return snap

    async def refresh_storage_sizes(self) -> BrowserStatusState:
        """Compute profile & binary disk usage off the event loop."""
        profile_bytes, browsers_bytes = await asyncio.gather(
            asyncio.to_thread(_dir_size_bytes, self.profile_dir),
            asyncio.to_thread(_dir_size_bytes, self.browsers_dir),
        )
        if (
            profile_bytes == self._snapshot.profile_bytes
            and browsers_bytes == self._snapshot.browsers_bytes
        ):
            return self._snapshot
        return self._emit(
            profile_bytes=profile_bytes,
            browsers_bytes=browsers_bytes,
        )

    def clear_messages(self) -> None:
        """Dismiss any transient notice or error banner."""
        if self._snapshot.notice or self._snapshot.error:
            self._emit(notice="", notice_kind="success", error="")

    # -- Chromium download -----------------------------------------------

    async def install_chromium(self) -> bool:
        """Download Playwright's managed Chromium into ``self.browsers_dir``."""
        if self._snapshot.installing or self._snapshot.clearing or self._closing:
            return False
        desc = self._descriptor_provider()
        if desc is None:
            self._emit(
                playwright_available=False,
                error="Playwright is not installed in this Python environment.",
            )
            return False

        self._install_cancelled = False
        self.browsers_dir.mkdir(parents=True, exist_ok=True)
        self._emit(
            installing=True,
            download_progress=0.0,
            download_detail="Preparing Chromium download…",
            notice="",
            notice_kind="success",
            error="",
        )

        env = os.environ.copy()
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(self.browsers_dir)
        env["PW_LANG_NAME"] = "python"
        env["PW_LANG_NAME_VERSION"] = f"{sys.version_info.major}.{sys.version_info.minor}"
        env.pop("PLAYWRIGHT_DOWNLOAD_NO_PROGRESS", None)

        last_error = ""
        rc = -1
        try:
            proc = await asyncio.create_subprocess_exec(
                str(desc.node_executable),
                str(desc.cli_script),
                "install",
                "--no-shell",
                "chromium",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
            )
            self._install_proc = proc
            if self._install_cancelled:
                await self._terminate_installer()
                await self._cleanup_incomplete_install(desc)
                browsers_bytes = await asyncio.to_thread(
                    _dir_size_bytes, self.browsers_dir
                )
                self._emit(
                    installed=find_installed_chromium(self.browsers_dir, desc) is not None,
                    installing=False,
                    download_progress=None,
                    download_detail="",
                    browsers_bytes=browsers_bytes,
                    notice="Chromium download cancelled",
                    notice_kind="info",
                    error="",
                )
                return False
            assert proc.stdout is not None
            buf = ""
            while True:
                chunk = await proc.stdout.read(256)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                while "\r" in buf or "\n" in buf:
                    idx_r = buf.find("\r")
                    idx_n = buf.find("\n")
                    split_at = min(i for i in (idx_r, idx_n) if i != -1)
                    line = _clean_line(buf[:split_at])
                    buf = buf[split_at + 1 :]
                    if not line:
                        continue
                    last_error = self._consume_install_line(line, last_error)
            if buf.strip():
                last_error = self._consume_install_line(_clean_line(buf), last_error)
            rc = await proc.wait()
        except asyncio.CancelledError:
            await self._terminate_installer()
            await self._cleanup_incomplete_install(desc)
            self._emit(
                installing=False,
                download_progress=None,
                download_detail="",
            )
            raise
        except Exception as exc:  # noqa: BLE001 - surface spawn failures
            await self._cleanup_incomplete_install(desc)
            self._emit(
                installing=False,
                download_progress=None,
                download_detail="",
                error=f"Download failed: {_short_error(exc)}",
            )
            return False
        finally:
            self._install_proc = None

        if self._install_cancelled:
            await self._cleanup_incomplete_install(desc)
            browsers_bytes = await asyncio.to_thread(_dir_size_bytes, self.browsers_dir)
            self._emit(
                installed=find_installed_chromium(self.browsers_dir, desc) is not None,
                installing=False,
                download_progress=None,
                download_detail="",
                browsers_bytes=browsers_bytes,
                notice="Chromium download cancelled",
                notice_kind="info",
                error="",
            )
            return False

        installed = rc == 0 and find_installed_chromium(self.browsers_dir, desc) is not None
        browsers_bytes = await asyncio.to_thread(_dir_size_bytes, self.browsers_dir)
        if installed:
            self._emit(
                installed=True,
                installing=False,
                download_progress=None,
                download_detail="",
                browsers_bytes=browsers_bytes,
                notice=(
                    f"Chromium {desc.version} downloaded and ready"
                    if desc.version
                    else "Chromium downloaded and ready"
                ),
                notice_kind="success",
                error="",
            )
            return True

        await self._cleanup_incomplete_install(desc)
        detail = last_error or f"Installer exited with status {rc}"
        self._emit(
            installed=False,
            installing=False,
            download_progress=None,
            download_detail="",
            browsers_bytes=browsers_bytes,
            error=f"Chromium download failed: {detail}",
        )
        return False

    async def cancel_install(self) -> None:
        """Cancel an in-progress Chromium download cleanly."""
        if not self._snapshot.installing:
            return
        self._install_cancelled = True
        self._emit(download_detail="Cancelling download…")
        await self._terminate_installer()

    def _consume_install_line(self, line: str, last_error: str) -> str:
        lower = line.lower()
        if "error" in lower or "failed" in lower:
            last_error = line
        pct_match = _PERCENT_RE.search(line)
        if pct_match:
            pct = max(0, min(100, int(pct_match.group(1))))
            detail = self._snapshot.download_detail or "Downloading Chromium…"
            head = detail.split(" · ", 1)[0]
            self._emit(
                download_progress=pct / 100.0,
                download_detail=f"{head} · {pct}%",
            )
            return last_error
        if lower.startswith("downloading "):
            self._emit(
                download_progress=0.0,
                download_detail=line,
            )
        elif "downloaded to" in lower:
            self._emit(
                download_progress=1.0,
                download_detail=line,
            )
        return last_error

    async def _terminate_installer(self) -> None:
        proc = self._install_proc
        self._install_proc = None
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:  # noqa: BLE001 - force kill fallback
            try:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass

    async def _cleanup_incomplete_install(self, desc: ChromiumDescriptor) -> None:
        install_dir = self.browsers_dir / f"chromium-{desc.revision}"
        if install_dir.exists() and not (install_dir / "INSTALLATION_COMPLETE").is_file():
            try:
                await asyncio.to_thread(shutil.rmtree, install_dir)
            except OSError:
                pass

    # -- Chromium launch / navigation / lifecycle ------------------------

    async def launch(
        self,
        url: str | None = None,
        *,
        navigate_existing: bool = True,
    ) -> Any:
        """Launch the managed Chromium window (or bring it to front).

        Holds ``_op_lock`` only while spawning the browser process; initial
        navigation runs outside the lock so Close / Clear stay instant even on
        slow sites.
        """
        page: Any = None
        should_navigate = False
        target = normalize_browser_url(url or self._snapshot.current_url or DEFAULT_BROWSER_URL)

        async with self._op_lock:
            if self._closing or self._snapshot.clearing or self._snapshot.installing:
                return None

            # Already running and connected: reuse live page.
            if self._context is not None and self._context_is_alive() and self.pages:
                page = self._ensure_active_page()
                should_navigate = bool(url) and navigate_existing
            else:
                # Tear down any dead/windowless remnant before fresh launch.
                if self._context is not None or self._playwright is not None:
                    await self._teardown_playwright()

                desc = self._descriptor_provider()
                if desc is None:
                    self._emit(
                        playwright_available=False,
                        error="Playwright is not installed.",
                    )
                    return None
                if find_installed_chromium(self.browsers_dir, desc) is None:
                    self._emit(
                        installed=False,
                        error="Download Chromium first before launching the browser.",
                    )
                    return None

                self.profile_dir.mkdir(parents=True, exist_ok=True)
                self._emit(
                    launching=True, notice="", notice_kind="success", error=""
                )
                try:
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(self.browsers_dir)
                    pw_ctx = (
                        self._playwright_factory()
                        if self._playwright_factory is not None
                        else self._default_playwright()
                    )
                    self._playwright = await pw_ctx.start()
                    # Strictly launch Playwright's managed Chromium — never pass
                    # ``channel`` or system browser paths.
                    context = await self._playwright.chromium.launch_persistent_context(
                        user_data_dir=str(self.profile_dir),
                        headless=False,
                        viewport=None,
                        accept_downloads=False,
                        ignore_default_args=["--enable-automation"],
                    )
                    self._lifecycle += 1
                    lifecycle = self._lifecycle
                    self._context = context
                    add_init_script = getattr(context, "add_init_script", None)
                    if callable(add_init_script):
                        try:
                            await add_init_script(SETTLE_INSTALL_JS)
                        except Exception:  # noqa: BLE001 - probe is best-effort
                            pass
                    context.on(
                        "page",
                        lambda p, token=lifecycle: self._on_context_page(p, token=token),
                    )
                    context.on(
                        "close",
                        lambda *_args, token=lifecycle: self._on_context_close(token=token),
                    )
                    browser = getattr(context, "browser", None)
                    if browser is not None and hasattr(browser, "on"):
                        try:
                            browser.on(
                                "disconnected",
                                lambda *_args, token=lifecycle: self._on_context_close(
                                    token=token
                                ),
                            )
                        except Exception:  # noqa: BLE001
                            pass

                    existing = list(context.pages)
                    page = existing[0] if existing else await context.new_page()
                    for p in context.pages:
                        self._attach_page(p)
                    self._active_page = page
                    if url is not None and not navigate_existing:
                        should_navigate = False
                    else:
                        page_url = str(getattr(page, "url", "") or "")
                        should_navigate = (
                            bool(url)
                            or not page_url
                            or page_url == "about:blank"
                        )
                    self._emit(
                        launching=False,
                        running=True,
                        navigating=bool(should_navigate),
                        error="",
                    )
                except BaseException as exc:
                    await self._teardown_playwright()
                    self._emit(
                        launching=False,
                        running=False,
                        navigating=False,
                        tabs=(),
                        error=(
                            f"Could not launch Chromium: {_short_error(exc)}"
                            if isinstance(exc, Exception)
                            else ""
                        ),
                    )
                    if not isinstance(exc, Exception):
                        raise
                    return None

        if page is None:
            return None

        # Perform navigation and window focus OUTSIDE _op_lock so Close/Clear
        # never block behind a slow website.
        if should_navigate:
            try:
                await self._goto_page(page, target)
            except Exception as exc:  # noqa: BLE001 - page may still be loading
                if self._context is not None and not page.is_closed():
                    self._emit(
                        error=f"Navigation warning: {_short_error(exc)}",
                        navigating=False,
                    )
            finally:
                if self._snapshot.navigating:
                    self._emit(navigating=False)
        if self._context is not None and not page.is_closed():
            await self._bring_to_front(page)
            await self._sync_tabs()
        return page

    def _default_playwright(self) -> Any:
        from playwright.async_api import async_playwright

        return async_playwright()

    async def ensure_running(self) -> Any:
        """Return the live active ``Page``, launching Chromium if needed."""
        if self._closing:
            return None
        if self._snapshot.clearing:
            raise RuntimeError("Browser data is being cleared. Wait for it to finish.")
        if self._snapshot.installing:
            raise RuntimeError(
                "Chromium is still downloading. Wait for it to finish before retrying."
            )
        if self._context is not None and self._context_is_alive() and self.pages:
            await self.sync_active_page()
            return self._ensure_active_page()
        return await self.launch("about:blank", navigate_existing=False)

    async def navigate(self, raw: str) -> None:
        """Navigate the active tab (launching Chromium automatically if ready)."""
        target = normalize_browser_url(raw)
        self._emit(current_url=target, notice="", notice_kind="success", error="")
        if not self._snapshot.running:
            if not self._snapshot.installed:
                self._emit(error="Download Chromium first before opening a URL.")
                return
            await self.launch(target)
            return
        page = self._ensure_active_page()
        if page is None:
            await self.launch(target)
            return
        self._emit(navigating=True)
        try:
            await self._goto_page(page, target)
            await self._bring_to_front(page)
            await self._sync_tabs()
        except Exception as exc:  # noqa: BLE001 - surface navigation failures
            if self._context is not None:
                self._emit(
                    error=f"Could not open URL: {_short_error(exc)}",
                    navigating=False,
                )
        finally:
            if self._snapshot.navigating:
                self._emit(navigating=False)

    async def _history_nav(self, page: Any, *, forward: bool) -> None:
        label = "forward" if forward else "back"
        before = str(getattr(page, "url", "") or "")
        self.clear_messages()
        self._emit(navigating=True)
        try:
            response = (
                await page.go_forward(
                    wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                )
                if forward
                else await page.go_back(
                    wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
                )
            )
            await self._sync_tabs()
            after = str(getattr(page, "url", "") or "")
            if response is None and after == before:
                self._emit(
                    notice=f"No {label} history available.",
                    notice_kind="info",
                )
        except Exception:  # noqa: BLE001 - no history or closed
            pass
        finally:
            if self._snapshot.navigating:
                self._emit(navigating=False)

    async def go_back(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        await self._history_nav(page, forward=False)

    async def go_forward(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        await self._history_nav(page, forward=True)

    async def reload(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        self.clear_messages()
        self._emit(navigating=True)
        try:
            await page.reload(wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS)
            await self._sync_tabs()
        except Exception as exc:  # noqa: BLE001
            if self._context is not None:
                self._emit(
                    error=f"Reload failed: {_short_error(exc)}",
                    navigating=False,
                )
        finally:
            if self._snapshot.navigating:
                self._emit(navigating=False)

    async def focus_window(self) -> None:
        """Bring the running Chromium window to front, or launch it."""
        page = self._ensure_active_page()
        if page is None:
            await self.launch()
            return
        await self._bring_to_front(page)

    async def new_tab(self, url: str = DEFAULT_BROWSER_URL) -> Any:
        """Open a new tab inside the managed Chromium window; return its page."""
        if self._closing or self._snapshot.clearing or self._snapshot.installing:
            return None
        target = normalize_browser_url(url)
        page: Any = None
        reused_blank = False
        if self._context is None or not self._context_is_alive() or not self.pages:
            # Serialize through ensure_running() and reuse its fresh blank page
            # as the requested tab instead of navigating a concurrently opened
            # existing page or creating a duplicate blank tab.
            launched = await self.ensure_running()
            if launched is None or self._context is None or not self._context_is_alive():
                return launched
            live_now = self.pages
            if len(live_now) == 1 and str(
                getattr(live_now[0], "url", "") or ""
            ) in ("", "about:blank"):
                page = live_now[0]
                reused_blank = True
        previous_active = self._active_page
        self.clear_messages()
        self._emit(navigating=True)
        try:
            if not reused_blank:
                page = await self._context.new_page()
                self._attach_page(page)
            self._active_page = page
            await self._goto_page(page, target)
            await self._bring_to_front(page)
            await self._sync_tabs()
            return page
        except Exception as exc:  # noqa: BLE001
            if not reused_blank and page is not None:
                try:
                    await page.close()
                except Exception:  # noqa: BLE001 - best-effort rollback
                    pass
            live = self.pages
            self._active_page = (
                previous_active
                if any(item is previous_active for item in live)
                else (live[-1] if live else None)
            )
            if self._context is not None:
                self._emit(
                    error=f"Could not open tab: {_short_error(exc)}",
                    navigating=False,
                )
            return None
        finally:
            if self._snapshot.navigating:
                self._emit(navigating=False)

    async def activate_tab(self, index: int) -> bool:
        """Switch focus to the tab at ``index``; return whether it existed."""
        if self._closing or self._snapshot.clearing:
            return False
        live = self.pages
        if not (0 <= index < len(live)):
            return False
        self._active_page = live[index]
        await self._bring_to_front(self._active_page)
        await self._sync_tabs()
        return True

    async def close_tab(self, index: int) -> bool:
        """Close the tab at ``index``; return whether it existed."""
        if self._closing or self._snapshot.clearing:
            return False
        live = self.pages
        if not (0 <= index < len(live)):
            return False
        target = live[index]
        try:
            await target.close()
        except Exception as exc:  # noqa: BLE001
            if self._context is not None:
                self._emit(error=f"Could not close tab: {_short_error(exc)}")
            return False
        is_closed = getattr(target, "is_closed", None)
        if callable(is_closed):
            try:
                if not is_closed():
                    return False
            except Exception:  # noqa: BLE001 - treat as not confirmed
                return False
        if any(page is target for page in self.pages):
            return False
        if not self.pages:
            await self.close_browser()
        else:
            await self._sync_tabs()
        return True

    async def close_browser(self) -> None:
        """Close the running Chromium window cleanly (keeping profile intact)."""
        async with self._op_lock:
            await self._teardown_playwright()
            profile_bytes = await asyncio.to_thread(_dir_size_bytes, self.profile_dir)
            self._emit(
                launching=False,
                running=False,
                navigating=False,
                tabs=(),
                profile_bytes=profile_bytes,
            )

    async def clear_data(self) -> None:
        """Completely wipe ``browser-profile/`` (cache, cookies, logins, storage)."""
        if self._snapshot.clearing or self._snapshot.installing:
            return
        self._emit(clearing=True, notice="", notice_kind="success", error="")
        error_msg = ""
        notice_msg = ""
        profile_bytes = 0
        torn_down = False
        try:
            async with self._op_lock:
                had_files = self.profile_dir.exists()
                before_bytes = (
                    await asyncio.to_thread(_dir_size_bytes, self.profile_dir) if had_files else 0
                )
                await self._teardown_playwright()
                torn_down = True
                await self._wipe_profile_dir()
                if had_files and before_bytes > 0:
                    notice_msg = (
                        f"Cleared all Chromium data ({format_bytes(before_bytes)} "
                        "freed — cache, cookies, logins, and storage)"
                    )
                elif had_files:
                    notice_msg = "Cleared all Chromium data (cache, cookies, logins, and storage)"
                else:
                    notice_msg = "Browser profile is already clean"
        except Exception as exc:  # noqa: BLE001 - surface filesystem lock errors
            profile_bytes = await asyncio.to_thread(_dir_size_bytes, self.profile_dir)
            error_msg = f"Could not clear browser data: {_short_error(exc)}"
        finally:
            keep_open = bool(error_msg) and not torn_down
            self._emit(
                running=self._snapshot.running if keep_open else False,
                launching=False,
                navigating=False,
                clearing=False,
                tabs=self._snapshot.tabs if keep_open else (),
                current_url=(
                    self._snapshot.current_url if keep_open else DEFAULT_BROWSER_URL
                ),
                current_title=self._snapshot.current_title if keep_open else "",
                profile_bytes=profile_bytes,
                notice=notice_msg,
                notice_kind=(
                    "info"
                    if notice_msg == "Browser profile is already clean"
                    else "success"
                ),
                error=error_msg,
            )

    async def close(self) -> None:
        """Shut down installer subprocesses and Chromium on app exit."""
        self._closing = True
        await self._terminate_installer()
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        async with self._op_lock:
            await self._teardown_playwright()

    # -- internal helpers ------------------------------------------------

    async def _wipe_profile_dir(self) -> None:
        if not self.profile_dir.exists():
            return
        last_exc: Exception | None = None
        for attempt in range(6):
            try:
                await asyncio.to_thread(shutil.rmtree, self.profile_dir)
                return
            except OSError as exc:
                last_exc = exc
                if attempt < 5:
                    await asyncio.sleep(0.25)
        if last_exc is not None:
            raise last_exc

    async def _teardown_playwright(self) -> None:
        self._lifecycle += 1
        ctx = self._context
        pw = self._playwright
        self._context = None
        self._playwright = None
        self._active_page = None
        self._page_titles.clear()
        self._attached_pages.clear()
        self._page_order.clear()
        self._recent_events.clear()
        self._clear_page_watchers()
        if ctx is not None:
            try:
                await asyncio.wait_for(ctx.close(), timeout=self._teardown_timeout)
            except Exception:  # noqa: BLE001 - timeout or already closed
                pass
        if pw is not None:
            try:
                await asyncio.wait_for(pw.stop(), timeout=self._teardown_timeout)
            except Exception:  # noqa: BLE001 - timeout or already stopped
                pass

    def _clear_page_watchers(self) -> None:
        for watcher in self._page_watchers:
            watcher.close()
        self._page_watchers.clear()

    def _ensure_active_page(self) -> Any:
        live = self.pages
        if not live:
            self._active_page = None
            return None
        if self._active_page in live:
            return self._active_page
        self._active_page = live[-1]
        return self._active_page

    async def _goto_page(self, page: Any, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS)

    async def _bring_to_front(self, page: Any) -> None:
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001 - window may be minimized/closing
            pass

    def _attach_page(self, page: Any) -> None:
        pid = id(page)
        if not any(existing is page for existing in self._page_order):
            self._page_order.append(page)
        if pid in self._attached_pages:
            return
        self._attached_pages.add(pid)

        def _schedule_sync(_arg: Any = None) -> None:
            if not self._closing:
                self._request_sync_tabs()

        def _on_frame(frame: Any) -> None:
            try:
                if frame == page.main_frame:
                    _schedule_sync()
            except Exception:  # noqa: BLE001
                pass

        def _on_page_close(_p: Any = None) -> None:
            self._page_titles.pop(pid, None)
            self._attached_pages.discard(pid)
            old_index = next(
                (
                    idx
                    for idx, existing in enumerate(self._page_order)
                    if existing is page
                ),
                None,
            )
            if old_index is not None:
                self._page_order.pop(old_index)
            if self._active_page is page:
                remaining = list(self._page_order)
                if remaining:
                    # Match Chromium's tab-strip behavior: focus the tab that
                    # slides into the closed slot, or the previous tab at the end.
                    next_index = min(
                        old_index if old_index is not None else len(remaining) - 1,
                        len(remaining) - 1,
                    )
                    self._active_page = remaining[next_index]
                else:
                    self._active_page = None
            if not self._closing:
                if not self.pages:
                    self._spawn_bg(self._close_when_no_pages())
                else:
                    _schedule_sync()

        def _on_dialog(dialog: Any) -> None:
            kind = str(getattr(dialog, "type", "") or "dialog")
            raw_message = " ".join(str(getattr(dialog, "message", "") or "").split())
            if len(raw_message) > 200:
                raw_message = raw_message[:197] + "…"
            summary = (
                f'[Dialog dismissed] {kind}: "{raw_message}"'
                if raw_message
                else f"[Dialog dismissed] {kind}"
            )
            self._record_event(summary)

            async def _dismiss() -> None:
                try:
                    await dialog.dismiss()
                except Exception:  # noqa: BLE001 - dialog may already be closed
                    pass

            self._spawn_bg(_dismiss())

        def _on_download(download: Any) -> None:
            filename = str(getattr(download, "suggested_filename", "") or "").strip()
            summary = (
                f"[Download blocked] {filename}"
                if filename
                else "[Download blocked] file download disabled"
            )
            self._record_event(summary)

            async def _cancel() -> None:
                cancel = getattr(download, "cancel", None)
                if callable(cancel):
                    try:
                        await cancel()
                    except Exception:  # noqa: BLE001 - download may already be canceled
                        pass

            self._spawn_bg(_cancel())

        def _on_page_error(err: Any) -> None:
            raw_message = " ".join(str(err or "").split())
            if not raw_message:
                return
            if len(raw_message) > 200:
                raw_message = raw_message[:197] + "…"
            self._record_event(f"[Page error] {raw_message}", notify=False)

        def _on_console(msg: Any) -> None:
            msg_type = str(getattr(msg, "type", "") or "").lower()
            if msg_type != "error":
                return
            raw_text = " ".join(str(getattr(msg, "text", "") or "").split())
            if not raw_text:
                return
            if len(raw_text) > 200:
                raw_text = raw_text[:197] + "…"
            self._record_event(f"[Console error] {raw_text}", notify=False)

        try:
            page.on("framenavigated", _on_frame)
            page.on("load", _schedule_sync)
            page.on("close", _on_page_close)
            page.on("dialog", _on_dialog)
            page.on("download", _on_download)
            page.on("pageerror", _on_page_error)
            page.on("console", _on_console)
        except Exception:  # noqa: BLE001
            pass

    def _on_context_page(self, page: Any, *, token: int | None = None) -> None:
        if token is not None and token != self._lifecycle:
            return
        self._attach_page(page)
        self._active_page = page
        self._notify_page_watchers(page)
        if not self._closing:
            self._request_sync_tabs()

    def _on_context_close(
        self,
        _ctx: Any = None,
        *,
        token: int | None = None,
    ) -> None:
        # Fired when Chromium quits (e.g. Cmd+Q / OS exit / crash).
        if token is not None and token != self._lifecycle:
            return
        if self._context is None and not self._snapshot.running:
            return
        generation = self._lifecycle
        pw = self._playwright
        self._playwright = None
        self._context = None
        self._active_page = None
        self._page_titles.clear()
        self._attached_pages.clear()
        self._page_order.clear()
        self._recent_events.clear()
        self._clear_page_watchers()
        self._emit(launching=False, running=False, navigating=False, tabs=())
        if not self._closing:
            self._spawn_bg(self._handle_external_close(pw, generation))

    async def _close_when_no_pages(self) -> None:
        """Shut down the windowless macOS Chromium process when its last tab closes."""
        await asyncio.sleep(self._last_window_grace)
        if self._closing or self._op_lock.locked() or self._context is None or self.pages:
            return
        await self.close_browser()

    async def _handle_external_close(
        self,
        pw: Any = None,
        generation: int | None = None,
    ) -> None:
        if generation is None:
            generation = self._lifecycle
        if pw is not None:
            try:
                await asyncio.wait_for(pw.stop(), timeout=self._teardown_timeout)
            except Exception:  # noqa: BLE001
                pass
        profile_bytes = await asyncio.to_thread(_dir_size_bytes, self.profile_dir)
        if generation != self._lifecycle or self._context is not None:
            return
        self._emit(
            launching=False,
            running=False,
            navigating=False,
            tabs=(),
            profile_bytes=profile_bytes,
        )

    def _request_sync_tabs(self) -> None:
        """Coalesce rapid page navigation/load bursts into one sync pass."""
        if self._sync_in_flight:
            self._sync_pending = True
            return
        self._sync_in_flight = True
        self._spawn_bg(self._run_sync_loop())

    async def _run_sync_loop(self) -> None:
        try:
            while True:
                self._sync_pending = False
                await self._sync_tabs()
                if not self._sync_pending or self._closing:
                    break
        finally:
            self._sync_in_flight = False

    async def _sync_tabs(self) -> None:
        async with self._sync_lock:
            await self._sync_tabs_once()

    async def _sync_tabs_once(self) -> None:
        context = self._context
        lifecycle = self._lifecycle
        live = self.pages
        if not live:
            self._page_order.clear()
            if not self._context_is_alive():
                if self._snapshot.running or self._snapshot.tabs:
                    self._emit(launching=False, running=False, tabs=())
            elif not self._closing and not self._op_lock.locked():
                self._spawn_bg(self._close_when_no_pages())
            return
        self._page_order[:] = [
            page
            for page in self._page_order
            if any(page is live_page for live_page in live)
        ]
        for page in live:
            if not any(existing is page for existing in self._page_order):
                self._page_order.append(page)
        await self.sync_active_page()
        if lifecycle != self._lifecycle or self._context is not context:
            return
        live = self.pages
        if not live:
            return
        active = self._ensure_active_page()
        tabs: list[BrowserTabState] = []
        active_url = self._snapshot.current_url or DEFAULT_BROWSER_URL
        active_title = self._snapshot.current_title
        for idx, page in enumerate(live):
            pid = id(page)
            url = str(getattr(page, "url", "") or "")
            try:
                title = str(await page.title() or "").strip()
                self._page_titles[pid] = title
            except Exception:  # noqa: BLE001 - navigating
                title = self._page_titles.get(pid, "")
            # Abort if the context was closed/replaced while awaiting titles.
            if lifecycle != self._lifecycle or self._context is not context:
                return
            is_active = page is active
            tabs.append(
                BrowserTabState(
                    index=idx,
                    url=url,
                    title=title,
                    active=is_active,
                )
            )
            if is_active:
                active_url = url or DEFAULT_BROWSER_URL
                active_title = title
        if (
            lifecycle != self._lifecycle
            or self._context is not context
            or tuple(self.pages) != tuple(live)
        ):
            return
        self._emit(
            running=True,
            tabs=tuple(tabs),
            current_url=active_url,
            current_title=active_title,
        )
