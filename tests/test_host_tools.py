"""Host-tool injection was removed; browser capability is now core-owned.

These tests guard the replacement boundary: no public host-tool registration
API, no ``_host`` adapter, normal sessions never expose ``browser``, and the
standalone Browser Use session is created through ``Engine`` directly.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import pytest

from on_core import Engine, views
from on_core._internal.actions import tools as tool_catalog
from on_core._internal.guards.permissions_decision import (
    build_tool_permission_request,
    decide_tool_permission,
)
from on_core._internal.loop.tool_dispatch import call_tool_function
from on_core._internal.state.types import ApprovalMode, ToolCapability, ToolPermission


class _FakeManager:
    def __init__(self) -> None:
        self.active_page = type(
            "_Page",
            (),
            {"actions": [("goto", "https://example.com")]},
        )()
        self._pages = [self.active_page]

    @property
    def snapshot(self):
        from types import SimpleNamespace

        return SimpleNamespace(
            error="",
            running=True,
            installed=True,
            installing=False,
            clearing=False,
            playwright_available=True,
            tabs=(),
        )

    @property
    def pages(self):
        return tuple(self._pages)

    async def ensure_running(self):
        return self.active_page

    async def sync_tabs(self) -> None:
        return None


def test_host_tool_api_is_removed_from_public_and_internal_surface() -> None:
    engine = Engine()
    assert not hasattr(engine, "register_host_tool")
    assert not hasattr(tool_catalog, "_host")
    with pytest.raises(ImportError):
        __import__("on_core._internal.actions.tools._host")
    for forbidden in ("HOST_READ", "HOST_ACTION"):
        assert not hasattr(ToolCapability, forbidden)


async def test_normal_sessions_never_expose_browser_tool(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine(tmp_path / "data") as engine:
        session = engine.create_session(ws)
        assert "browser" not in session._session_orchestrator.tools
        assert session.has_tool("browser") is False
        assert session.snapshot().workspace == str(ws.resolve())
        await session.close()


async def test_browser_use_session_is_core_owned_and_minimal(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine(tmp_path / "data") as engine:
        engine._browser_tool = __import__(
            "on_core._internal_browser_use", fromlist=["BrowserToolRuntime"]
        ).BrowserToolRuntime(_FakeManager())
        session = engine.create_browser_session()
        runtime = engine._browser_sessions[session.session_id]
        assert set(runtime.tools) == {"browser"}
        assert runtime.tools["browser"].capability is ToolCapability.BROWSER
        assert session.snapshot().reasoning_effort == "medium"
        assert not hasattr(session, "commands")
        assert not hasattr(session, "skills")
        assert not hasattr(session, "tool_view")
        # Browser Use is never saved into normal session storage.
        with pytest.raises(ValueError, match="Unknown session"):
            engine.save_session(session)
        await session.close()


def test_browser_tool_permission_is_auto_and_isolated_from_plan_capabilities() -> None:
    from on_core._internal_browser_use import BrowserToolRuntime, make_browser_tool

    tool = make_browser_tool(BrowserToolRuntime(object()))  # type: ignore[arg-type]
    request = build_tool_permission_request(
        tool,
        {"action": "click", "ref": "e1"},
        Path("/"),
    )
    assert request.capability is ToolCapability.BROWSER
    assert (
        decide_tool_permission(
            request,
            approval=ApprovalMode.AUTO,
            web_search_enabled=False,
        ).result
        is ToolPermission.ALLOW
    )
    # Browser actions are not part of the coding session's plan allowlist.
    assert (
        decide_tool_permission(
            request,
            approval=ApprovalMode.PLAN,
            web_search_enabled=False,
        ).result
        is ToolPermission.DENY
    )


async def test_browser_tool_runs_through_browser_session_pipeline(tmp_path: Path) -> None:
    from on_core._internal_browser_use import BrowserToolRuntime

    manager = _FakeManager()
    async with Engine(tmp_path / "data") as engine:
        engine._browser_tool = BrowserToolRuntime(manager)  # type: ignore[arg-type]
        session = engine.create_browser_session()
        runtime = engine._browser_sessions[session.session_id]
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "snapshot"},
            call_id="b1",
            outputs_dir=runtime.outputs_dir,
        )
        # The fake manager has no real page attributes, so the tool reports a
        # clean error instead of raising out of the pipeline.
        assert result
        await session.close()


def test_browser_session_available_in_local_mode() -> None:
    async def _run() -> None:
        async with Engine() as engine:
            session = engine.create_browser_session()
            assert session.state == "created"
            await session.close()

    asyncio.run(_run())


def test_browser_use_views_are_plain_public_dataclasses() -> None:
    status = views.BrowserStatusOutput(
        installed=True,
        running=True,
        current_url="https://example.com",
        tabs=(views.BrowserTabOutput(index=0, url="https://example.com"),),
    )
    assert status.tabs[0].url == "https://example.com"
    assert inspect.isclass(views.BrowserStatusOutput)
