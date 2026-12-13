"""Managed Playwright Chromium controller for On Harness.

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
from urllib.parse import quote_plus, urlparse

from .state.ui_state import BrowserSnapshot, BrowserTab

DEFAULT_BROWSER_URL = "https://www.bing.com"

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "[::1]"})
_PERCENT_RE = re.compile(r"(\d{1,3})%")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")

_GOTO_TIMEOUT_MS = 15_000
_TEARDOWN_TIMEOUT_S = 5.0
_LAST_WINDOW_GRACE_S = 0.15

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


def normalize_browser_url(raw: str) -> str:
    """Turn an omnibox entry into a navigable URL or search query."""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_BROWSER_URL
    lower = text.lower()
    if _SCHEME_RE.match(text) or lower.startswith("about:"):
        return text
    if not any(ch.isspace() for ch in text):
        authority = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        host = authority.split(":", 1)[0].lower()
        if host in _LOCAL_HOSTS or authority.lower().startswith("[::1]"):
            return f"http://{text}"
        if "." in host and not host.startswith(".") and not host.endswith("."):
            tld = host.rsplit(".", 1)[-1]
            if len(tld) >= 2 or tld.isdigit():
                return f"https://{text}"
    return f"https://www.bing.com/search?q={quote_plus(text)}"


def display_browser_host(url: str) -> str:
    """Short host label for the top bar subtitle."""
    parsed = urlparse(url or "")
    if parsed.netloc:
        return parsed.netloc.removeprefix("www.")
    if parsed.scheme == "file" and parsed.path:
        return parsed.path.rsplit("/", 1)[-1] or "local file"
    return url or "Chromium"


def format_bytes(size: int) -> str:
    """Compact human-readable byte size for storage display."""
    if size <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB")
    value = float(size)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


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
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


def _clean_line(raw: str) -> str:
    return _ANSI_RE.sub("", raw).strip()


class BrowserManager:
    """Imperative lifecycle controller for the managed Chromium browser."""

    def __init__(
        self,
        config_dir: Path,
        *,
        on_change: Callable[[BrowserSnapshot], None] | None = None,
        descriptor_provider: Callable[[], ChromiumDescriptor | None] = (
            chromium_descriptor
        ),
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
        self._page_titles: dict[int, str] = {}
        self._attached_pages: set[int] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._install_proc: asyncio.subprocess.Process | None = None
        self._install_cancelled = False
        self._sync_in_flight = False
        self._sync_pending = False
        self._op_lock = asyncio.Lock()
        self._closing = False

        desc = self._descriptor_provider()
        installed = (
            find_installed_chromium(self.browsers_dir, desc) is not None
        )
        self._snapshot = BrowserSnapshot(
            installed=installed,
            chromium_version=desc.version if desc else "",
            current_url=DEFAULT_BROWSER_URL,
            browsers_dir=str(self.browsers_dir),
            profile_dir=str(self.profile_dir),
            playwright_available=desc is not None,
        )

    # -- public inspection / AI attachment surface -----------------------

    @property
    def snapshot(self) -> BrowserSnapshot:
        return self._snapshot

    @property
    def context(self) -> Any:
        """Live Playwright ``BrowserContext`` (for future AI control)."""
        return self._context

    @property
    def active_page(self) -> Any:
        """Currently active Playwright ``Page`` (for future AI control)."""
        return self._active_page

    @property
    def pages(self) -> tuple[Any, ...]:
        """All currently open Playwright ``Page`` handles."""
        if self._context is None:
            return ()
        try:
            return tuple(
                p for p in self._context.pages if not p.is_closed()
            )
        except Exception:  # noqa: BLE001 - context may be closing
            return ()

    def set_listener(
        self, on_change: Callable[[BrowserSnapshot], None] | None
    ) -> None:
        self._on_change = on_change

    def _emit(self, **changes: Any) -> BrowserSnapshot:
        self._snapshot = replace(self._snapshot, **changes)
        if self._on_change is not None:
            self._on_change(self._snapshot)
        return self._snapshot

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

    def refresh_status(self) -> BrowserSnapshot:
        """Fast non-blocking status check; schedules async disk-usage refresh."""
        desc = self._descriptor_provider()
        installed = (
            find_installed_chromium(self.browsers_dir, desc) is not None
        )
        running = self._snapshot.running
        tabs = self._snapshot.tabs
        if self._context is not None and not self._context_is_alive():
            self._context = None
            self._active_page = None
            self._page_titles.clear()
            self._attached_pages.clear()
            running = False
            tabs = ()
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
            tabs=tabs,
            chromium_version=desc.version if desc else "",
            playwright_available=desc is not None,
        )
        if not self._closing:
            self._spawn_bg(self.refresh_storage_sizes())
        return snap

    async def refresh_storage_sizes(self) -> BrowserSnapshot:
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
            self._emit(notice="", error="")

    # -- Chromium download -----------------------------------------------

    async def install_chromium(self) -> bool:
        """Download Playwright's managed Chromium into ``self.browsers_dir``."""
        if (
            self._snapshot.installing
            or self._snapshot.clearing
            or self._closing
        ):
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
            error="",
        )

        env = os.environ.copy()
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(self.browsers_dir)
        env["PW_LANG_NAME"] = "python"
        env["PW_LANG_NAME_VERSION"] = (
            f"{sys.version_info.major}.{sys.version_info.minor}"
        )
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
                last_error = self._consume_install_line(
                    _clean_line(buf), last_error
                )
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
                error=f"Download failed: {exc}",
            )
            return False
        finally:
            self._install_proc = None

        if self._install_cancelled:
            await self._cleanup_incomplete_install(desc)
            browsers_bytes = await asyncio.to_thread(
                _dir_size_bytes, self.browsers_dir
            )
            self._emit(
                installed=find_installed_chromium(self.browsers_dir, desc)
                is not None,
                installing=False,
                download_progress=None,
                download_detail="",
                browsers_bytes=browsers_bytes,
                notice="Chromium download cancelled",
                error="",
            )
            return False

        installed = (
            rc == 0
            and find_installed_chromium(self.browsers_dir, desc) is not None
        )
        browsers_bytes = await asyncio.to_thread(
            _dir_size_bytes, self.browsers_dir
        )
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

    async def _cleanup_incomplete_install(
        self, desc: ChromiumDescriptor
    ) -> None:
        install_dir = self.browsers_dir / f"chromium-{desc.revision}"
        if (
            install_dir.exists()
            and not (install_dir / "INSTALLATION_COMPLETE").is_file()
        ):
            try:
                await asyncio.to_thread(shutil.rmtree, install_dir)
            except OSError:
                pass

    # -- Chromium launch / navigation / lifecycle ------------------------

    async def launch(self, url: str | None = None) -> Any:
        """Launch the managed Chromium window (or bring it to front).

        Holds ``_op_lock`` only while spawning the browser process; initial
        navigation runs outside the lock so Close / Clear stay instant even on
        slow sites.
        """
        page: Any = None
        should_navigate = False
        target = normalize_browser_url(
            url or self._snapshot.current_url or DEFAULT_BROWSER_URL
        )

        async with self._op_lock:
            if self._closing or self._snapshot.clearing:
                return None

            # Already running and connected: reuse live page.
            if self._context is not None and self._context_is_alive() and self.pages:
                page = self._ensure_active_page()
                should_navigate = bool(url)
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
                self._emit(launching=True, notice="", error="")
                try:
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(
                        self.browsers_dir
                    )
                    pw_ctx = (
                        self._playwright_factory()
                        if self._playwright_factory is not None
                        else self._default_playwright()
                    )
                    self._playwright = await pw_ctx.start()
                    # Strictly launch Playwright's managed Chromium — never pass
                    # ``channel`` or system browser paths.
                    self._context = (
                        await self._playwright.chromium.launch_persistent_context(
                            user_data_dir=str(self.profile_dir),
                            headless=False,
                            viewport=None,
                            ignore_default_args=["--enable-automation"],
                        )
                    )
                    self._context.on("page", self._on_context_page)
                    self._context.on("close", self._on_context_close)
                    browser = getattr(self._context, "browser", None)
                    if browser is not None and hasattr(browser, "on"):
                        try:
                            browser.on("disconnected", self._on_context_close)
                        except Exception:  # noqa: BLE001
                            pass

                    existing = list(self._context.pages)
                    page = (
                        existing[0]
                        if existing
                        else await self._context.new_page()
                    )
                    for p in self._context.pages:
                        self._attach_page(p)
                    self._active_page = page
                    should_navigate = (
                        not page.url or page.url == "about:blank" or bool(url)
                    )
                    self._emit(launching=False, running=True, error="")
                except BaseException as exc:
                    await self._teardown_playwright()
                    self._emit(
                        launching=False,
                        running=False,
                        tabs=(),
                        error=(
                            f"Could not launch Chromium: {exc}"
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
                    self._emit(error=f"Navigation warning: {exc}")
        if self._context is not None and not page.is_closed():
            await self._bring_to_front(page)
            await self._sync_tabs()
        return page

    def _default_playwright(self) -> Any:
        from playwright.async_api import async_playwright

        return async_playwright()

    async def ensure_running(self) -> Any:
        """Return the live active ``Page``, launching Chromium if needed."""
        if (
            self._context is not None
            and self._context_is_alive()
            and self.pages
        ):
            return self._ensure_active_page()
        return await self.launch()

    async def navigate(self, raw: str) -> None:
        """Navigate the active tab (launching Chromium automatically if ready)."""
        target = normalize_browser_url(raw)
        self._emit(current_url=target, notice="", error="")
        if not self._snapshot.running:
            if not self._snapshot.installed:
                self._emit(
                    error="Download Chromium first before opening a URL."
                )
                return
            await self.launch(target)
            return
        page = self._ensure_active_page()
        if page is None:
            await self.launch(target)
            return
        try:
            await self._goto_page(page, target)
            await self._bring_to_front(page)
            await self._sync_tabs()
        except Exception as exc:  # noqa: BLE001 - surface navigation failures
            if self._context is not None:
                self._emit(error=f"Could not open URL: {exc}")

    async def go_back(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        self.clear_messages()
        try:
            await page.go_back(
                wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
            )
            await self._sync_tabs()
        except Exception:  # noqa: BLE001 - no history or closed
            pass

    async def go_forward(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        self.clear_messages()
        try:
            await page.go_forward(
                wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
            )
            await self._sync_tabs()
        except Exception:  # noqa: BLE001 - no history or closed
            pass

    async def reload(self) -> None:
        page = self._ensure_active_page()
        if page is None:
            return
        self.clear_messages()
        try:
            await page.reload(
                wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
            )
            await self._sync_tabs()
        except Exception as exc:  # noqa: BLE001
            if self._context is not None:
                self._emit(error=f"Reload failed: {exc}")

    async def focus_window(self) -> None:
        """Bring the running Chromium window to front, or launch it."""
        page = self._ensure_active_page()
        if page is None:
            await self.launch()
            return
        await self._bring_to_front(page)

    async def new_tab(self, url: str = DEFAULT_BROWSER_URL) -> None:
        """Open a new tab inside the managed Chromium window."""
        if (
            self._context is None
            or not self._context_is_alive()
            or not self.pages
        ):
            await self.launch(url)
            return
        self.clear_messages()
        try:
            page = await self._context.new_page()
            self._attach_page(page)
            self._active_page = page
            await self._goto_page(page, normalize_browser_url(url))
            await self._bring_to_front(page)
            await self._sync_tabs()
        except Exception as exc:  # noqa: BLE001
            if self._context is not None:
                self._emit(error=f"Could not open tab: {exc}")

    async def activate_tab(self, index: int) -> None:
        """Switch focus to the tab at ``index``."""
        live = self.pages
        if not (0 <= index < len(live)):
            return
        self._active_page = live[index]
        await self._bring_to_front(self._active_page)
        await self._sync_tabs()

    async def close_tab(self, index: int) -> None:
        """Close the tab at ``index``."""
        live = self.pages
        if not (0 <= index < len(live)):
            return
        target = live[index]
        try:
            await target.close()
        except Exception:  # noqa: BLE001
            pass
        if not self.pages:
            await self.close_browser()
        else:
            await self._sync_tabs()

    async def close_browser(self) -> None:
        """Close the running Chromium window cleanly (keeping profile intact)."""
        async with self._op_lock:
            await self._teardown_playwright()
            profile_bytes = await asyncio.to_thread(
                _dir_size_bytes, self.profile_dir
            )
            self._emit(
                launching=False,
                running=False,
                tabs=(),
                profile_bytes=profile_bytes,
            )

    async def clear_data(self) -> None:
        """Completely wipe ``browser-profile/`` (cache, cookies, logins, storage)."""
        if self._snapshot.clearing or self._snapshot.installing:
            return
        self._emit(clearing=True, notice="", error="")
        error_msg = ""
        notice_msg = ""
        profile_bytes = 0
        try:
            async with self._op_lock:
                had_files = self.profile_dir.exists()
                before_bytes = (
                    await asyncio.to_thread(_dir_size_bytes, self.profile_dir)
                    if had_files
                    else 0
                )
                await self._teardown_playwright()
                await self._wipe_profile_dir()
                if had_files and before_bytes > 0:
                    notice_msg = (
                        f"Cleared all Chromium data ({format_bytes(before_bytes)} "
                        "freed — cache, cookies, logins, and storage)"
                    )
                elif had_files:
                    notice_msg = (
                        "Cleared all Chromium data "
                        "(cache, cookies, logins, and storage)"
                    )
                else:
                    notice_msg = "Browser profile is already clean"
        except Exception as exc:  # noqa: BLE001 - surface filesystem lock errors
            profile_bytes = await asyncio.to_thread(
                _dir_size_bytes, self.profile_dir
            )
            error_msg = f"Could not clear browser data: {exc}"
        finally:
            self._emit(
                running=False if not error_msg else self._snapshot.running,
                launching=False,
                clearing=False,
                tabs=() if not error_msg else self._snapshot.tabs,
                current_url=(
                    DEFAULT_BROWSER_URL
                    if not error_msg
                    else self._snapshot.current_url
                ),
                current_title=(
                    "" if not error_msg else self._snapshot.current_title
                ),
                profile_bytes=profile_bytes,
                notice=notice_msg,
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
        ctx = self._context
        pw = self._playwright
        self._context = None
        self._playwright = None
        self._active_page = None
        self._page_titles.clear()
        self._attached_pages.clear()
        if ctx is not None:
            try:
                await asyncio.wait_for(
                    ctx.close(), timeout=self._teardown_timeout
                )
            except Exception:  # noqa: BLE001 - timeout or already closed
                pass
        if pw is not None:
            try:
                await asyncio.wait_for(
                    pw.stop(), timeout=self._teardown_timeout
                )
            except Exception:  # noqa: BLE001 - timeout or already stopped
                pass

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
        await page.goto(
            url, wait_until="domcontentloaded", timeout=_GOTO_TIMEOUT_MS
        )

    async def _bring_to_front(self, page: Any) -> None:
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001 - window may be minimized/closing
            pass

    def _attach_page(self, page: Any) -> None:
        pid = id(page)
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
            if self._active_page is page:
                self._active_page = None
            if not self._closing:
                if not self.pages:
                    self._spawn_bg(self._close_when_no_pages())
                else:
                    _schedule_sync()

        try:
            page.on("framenavigated", _on_frame)
            page.on("load", _schedule_sync)
            page.on("close", _on_page_close)
        except Exception:  # noqa: BLE001
            pass

    def _on_context_page(self, page: Any) -> None:
        self._attach_page(page)
        self._active_page = page
        if not self._closing:
            self._request_sync_tabs()

    def _on_context_close(self, _ctx: Any = None) -> None:
        # Fired when Chromium quits (e.g. Cmd+Q / OS exit / crash).
        if self._context is None and not self._snapshot.running:
            return
        self._context = None
        self._active_page = None
        self._page_titles.clear()
        self._attached_pages.clear()
        self._emit(launching=False, running=False, tabs=())
        if not self._closing:
            self._spawn_bg(self._handle_external_close())

    async def _close_when_no_pages(self) -> None:
        """Shut down the windowless macOS Chromium process when its last tab closes."""
        await asyncio.sleep(self._last_window_grace)
        if (
            self._closing
            or self._op_lock.locked()
            or self._context is None
            or self.pages
        ):
            return
        await self.close_browser()

    async def _handle_external_close(self) -> None:
        pw = self._playwright
        self._playwright = None
        if pw is not None:
            try:
                await asyncio.wait_for(
                    pw.stop(), timeout=self._teardown_timeout
                )
            except Exception:  # noqa: BLE001
                pass
        profile_bytes = await asyncio.to_thread(
            _dir_size_bytes, self.profile_dir
        )
        self._emit(
            launching=False,
            running=False,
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
        live = self.pages
        if not live:
            if not self._context_is_alive():
                if self._snapshot.running or self._snapshot.tabs:
                    self._emit(launching=False, running=False, tabs=())
            elif not self._closing and not self._op_lock.locked():
                self._spawn_bg(self._close_when_no_pages())
            return
        active = self._ensure_active_page()
        tabs: list[BrowserTab] = []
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
            is_active = page is active
            tabs.append(
                BrowserTab(
                    index=idx,
                    url=url,
                    title=title or display_browser_host(url),
                    active=is_active,
                )
            )
            if is_active:
                if url and url != "about:blank":
                    active_url = url
                active_title = title
        self._emit(
            running=True,
            tabs=tuple(tabs),
            current_url=active_url,
            current_title=active_title,
        )
