"""Tests for the built-in browser tools backed by the managed Chromium adapter."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from on_core import Engine, views
from on_core._internal.loop.tool_dispatch import call_tool_function
from on_core._internal_browser_use import BrowserToolRuntime
from on_core._internal_browser_use import BrowserToolRuntime as BrowserToolBackend
from on_desktop.formatting import activity_headline, tool_summary
from on_desktop.state.ui_state import ActivitySnapshot
from on_desktop.ui.theme import build_palette


def _browser_runtime(engine: object, session: object):
    return engine._browser_sessions[session.session_id]  # type: ignore[attr-defined]


class FakeLocator:
    def __init__(self, page: "FakePage", ref: str) -> None:
        self.page = page
        self.ref = ref
        self.first = self

    async def click(self, **kwargs: object) -> None:
        self.page.actions.append(("click", self.ref, kwargs))

    async def focus(self, **kwargs: object) -> None:
        self.page.actions.append(("focus", self.ref, kwargs))

    async def evaluate(self, expression: str, **kwargs: object) -> None:
        self.page.actions.append(("locator_evaluate", self.ref, expression))

    async def fill(self, text: str, **kwargs: object) -> None:
        self.page.actions.append(("fill", self.ref, text, kwargs))

    async def press_sequentially(self, text: str, **kwargs: object) -> None:
        self.page.actions.append(("press_sequentially", self.ref, text, kwargs))

    async def hover(self, **kwargs: object) -> None:
        self.page.actions.append(("hover", self.ref, kwargs))

    async def scroll_into_view_if_needed(self, **kwargs: object) -> None:
        self.page.actions.append(("scroll_into_view", self.ref, kwargs))

    async def select_option(self, **kwargs: object) -> None:
        self.page.actions.append(("select_option", self.ref, kwargs))

    async def wait_for(self, **kwargs: object) -> None:
        self.page.actions.append(("wait_for", self.ref, kwargs))

    def filter(self, **kwargs: object) -> "FakeLocator":
        self.page.actions.append(("filter", self.ref, kwargs))
        return self


class FakeKeyboard:
    def __init__(self, page: "FakePage") -> None:
        self.page = page

    async def press(self, key: str) -> None:
        self.page.actions.append(("keyboard_press", key))


class FakePage:
    def __init__(
        self,
        url: str = "http://localhost:3000/",
        title: str = "Test page",
        snapshot: str = 'heading "Hello" [ref=e1]\nbutton "Go" [ref=e2]',
    ) -> None:
        self.url = url
        self._title = title
        self._snapshot = snapshot
        self.actions: list[tuple[object, ...]] = []
        self.keyboard = FakeKeyboard(self)
        self.locators: dict[str, FakeLocator] = {}
        self.closed = False

    async def title(self) -> str:
        return self._title

    async def aria_snapshot(self, **kwargs: object) -> str:
        self.actions.append(("aria_snapshot", kwargs))
        return self._snapshot

    async def inner_text(self, selector: str, **kwargs: object) -> str:
        self.actions.append(("inner_text", selector, kwargs))
        return "fallback text"

    def get_by_ref(self, ref: str) -> FakeLocator:
        self.actions.append(("get_by_ref", ref))
        return self.locators.setdefault(ref, FakeLocator(self, ref))

    def get_by_text(self, text: str, exact: bool = False) -> FakeLocator:
        self.actions.append(("get_by_text", text, exact))
        return FakeLocator(self, text)

    async def goto(self, url: str, **kwargs: object) -> None:
        self.url = url
        self.actions.append(("goto", url, kwargs))

    async def go_back(self, **kwargs: object) -> None:
        self.actions.append(("go_back", kwargs))

    async def go_forward(self, **kwargs: object) -> None:
        self.actions.append(("go_forward", kwargs))

    async def reload(self, **kwargs: object) -> None:
        self.actions.append(("reload", kwargs))

    async def wait_for_url(self, url: object, **kwargs: object) -> None:
        self.actions.append(("wait_for_url", url, kwargs))

    async def wait_for_load_state(self, state: str, **kwargs: object) -> None:
        self.actions.append(("wait_for_load_state", state, kwargs))

    async def evaluate(self, script: str, arg: object = None) -> dict[str, int]:
        self.actions.append(("evaluate", script, arg))
        return {"y": 120, "height": 900}

    def is_closed(self) -> bool:
        return self.closed


class FakeManager:
    def __init__(self, pages: list[FakePage] | None = None, error: str = "") -> None:
        self._pages = list(pages) if pages is not None else [FakePage()]
        self.active_page = self._pages[0] if self._pages else None
        self.error = error
        self.sync_count = 0
        self.new_tab_urls: list[str] = []
        self.activated: list[int] = []
        self.closed_tabs: list[int] = []

    @property
    def pages(self) -> tuple[FakePage, ...]:
        return tuple(self._pages)

    @property
    def snapshot(self) -> SimpleNamespace:
        return SimpleNamespace(error=self.error, running=bool(self._pages))

    async def ensure_running(self) -> FakePage | None:
        if self.error and not self._pages:
            return None
        if not self._pages:
            self._pages = [FakePage()]
            self.active_page = self._pages[0]
        return self.active_page

    async def new_tab(self, url: str) -> FakePage:
        self.new_tab_urls.append(url)
        page = FakePage(url=url, title="New tab")
        self._pages.append(page)
        self.active_page = page
        return page

    async def activate_tab(self, index: int) -> None:
        self.activated.append(index)
        self.active_page = self._pages[index]

    async def close_tab(self, index: int) -> None:
        self.closed_tabs.append(index)
        del self._pages[index]
        if self.active_page not in self._pages:
            self.active_page = self._pages[-1] if self._pages else None

    async def sync_tabs(self) -> None:
        self.sync_count += 1


def _backend(manager: FakeManager | None = None) -> tuple[BrowserToolBackend, FakeManager]:
    mgr = manager or FakeManager()
    return BrowserToolBackend(mgr), mgr  # type: ignore[arg-type]


async def test_browser_tools_register_and_are_callable_through_session(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = FakeManager()
    backend = BrowserToolRuntime(manager)  # type: ignore[arg-type]
    async with Engine(tmp_path / "data") as engine:
        engine._browser_tool = backend
        normal = engine.create_session(ws)
        assert "browser" not in normal._session_orchestrator.tools
        session = engine.create_browser_session()
        runtime = _browser_runtime(engine, session)
        # Browser Use exposes exactly one tool: browser.
        assert set(runtime.tools) == {"browser"}
        assert runtime.tools["browser"].capability.value == "browser"
        assert any(
            schema["function"]["name"] == "browser" for schema in runtime._tool_schemas
        )
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "click", "ref": "[ref=e2]"},
            call_id="b1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Clicked [e2]" in result
        assert "get_by_ref" in str(manager.active_page.actions)
        await session.close()
        await normal.close()

async def test_navigate_url_validation_and_page_actions() -> None:
    backend, manager = _backend()
    result = await backend.dispatch({"action": "navigate", "url": "example.com"})
    page = manager.active_page
    assert "URL: https://example.com" in result
    assert "Title: Test page" in result
    assert any(
        action[0] == "goto" and action[1] == "https://example.com" for action in page.actions
    )
    assert manager.sync_count >= 1

    for bad in ("", "file:///etc/passwd", "javascript:alert(1)", "chrome://settings"):
        with pytest.raises(ValueError):
            await backend.dispatch({"action": "navigate", "url": bad})

    result = await backend.dispatch(
        {"action": "navigate", "url": "https://example.org", "new_tab": True}
    )
    assert manager.new_tab_urls == ["https://example.org"]
    assert "URL: https://example.org" in result

    back_result = await backend.dispatch({"action": "back"})
    assert "No back history available" in back_result
    assert any(action[0] == "go_back" for action in manager.active_page.actions)
    assert "forward" in (await backend.dispatch({"action": "forward"})).lower()
    assert any(action[0] == "go_forward" for action in manager.active_page.actions)
    assert "reload" in (await backend.dispatch({"action": "reload"})).lower()
    assert any(action[0] == "reload" for action in manager.active_page.actions)
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "jump"})


async def test_tabs_list_new_select_close_and_errors() -> None:
    first = FakePage(url="https://a.test/", title="Alpha")
    second = FakePage(url="https://b.test/", title="Beta")
    backend, manager = _backend(FakeManager([first, second]))
    listed = await backend.dispatch({"action": "tabs_list"})
    assert "1. https://a.test/ — Alpha (active)" in listed
    assert "2. https://b.test/ — Beta" in listed

    selected = await backend.dispatch({"action": "tabs_select", "index": 2})
    assert manager.activated == [1]
    assert "Selected tab 2" in selected
    assert manager.active_page is second

    closed = await backend.dispatch({"action": "tabs_close", "index": 1})
    assert manager.closed_tabs == [0]
    assert "Closed tab 1" in closed

    with pytest.raises(ValueError, match="out of range"):
        await backend.dispatch({"action": "tabs_select", "index": 9})
    with pytest.raises(ValueError, match="index is required"):
        await backend.dispatch({"action": "tabs_select"})
    with pytest.raises(ValueError, match="index is required"):
        await backend.dispatch({"action": "tabs_close"})

    new_result = await backend.dispatch({"action": "tabs_new"})
    assert manager.new_tab_urls[-1] == "about:blank"
    assert "Opened new tab" in new_result
    assert "Snapshot characters:" in new_result
    new_url_result = await backend.dispatch({"action": "tabs_new", "url": "https://c.test"})
    assert manager.new_tab_urls[-1] == "https://c.test"
    assert "URL: https://c.test" in new_url_result
    no_snap = await backend.dispatch(
        {"action": "tabs_new", "url": "https://c.test", "include_snapshot": False}
    )
    assert "Opened new tab." in no_snap
    assert "Snapshot characters:" not in no_snap
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "tabs_new", "url": "file:///tmp/x"})

    empty_backend, _ = _backend(FakeManager([]))
    assert "No built-in browser tabs" in await empty_backend.dispatch({"action": "tabs_list"})
    with pytest.raises(RuntimeError, match="No built-in browser tabs"):
        await empty_backend.dispatch({"action": "tabs_close", "index": 1})


async def test_snapshot_pagination_and_scroll_and_wait() -> None:
    long_snapshot = "x" * 1500 + "\nbutton \"Go\" [ref=e2]"
    page = FakePage(snapshot=long_snapshot)
    backend, manager = _backend(FakeManager([page]))

    snap = await backend.dispatch({"action": "snapshot"})
    assert "URL: http://localhost:3000/" in snap
    assert "Title: Test page" in snap
    assert "[ref=e2]" in snap
    assert any(
        action[0] == "aria_snapshot" and action[1].get("mode") == "ai"
        for action in page.actions
    )

    defaulted = await backend.dispatch(
        {"action": "snapshot", "interactive_only": False, "offset": None, "max_chars": None}
    )
    assert "Snapshot characters: 0-1521 of 1521" in defaulted
    paged = await backend.dispatch(
        {"action": "snapshot", "interactive_only": False, "offset": 1000, "max_chars": 1000}
    )
    assert "Snapshot characters: 1000-1521 of 1521" in paged
    assert "Continue with offset=1521" not in paged
    with pytest.raises(ValueError, match="beyond snapshot length"):
        await backend.dispatch({"action": "snapshot", "offset": 99999})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "snapshot", "max_chars": 10})

    default_scroll = await backend.dispatch(
        {"action": "scroll", "direction": "down", "amount": None}
    )
    assert "Scrolled down 1 viewport" in default_scroll
    scrolled = await backend.dispatch({"action": "scroll", "direction": "down", "amount": 2})
    assert "Scrolled down 2 viewports" in scrolled
    assert any(
        action[0] == "evaluate" and action[2] == {"direction": "down", "delta": 2}
        for action in page.actions
    )
    top = await backend.dispatch({"action": "scroll", "direction": "top"})
    assert "Scrolled to top" in top
    ref_scroll = await backend.dispatch({"action": "scroll", "ref": "e2"})
    assert "Scrolled [e2] into view" in ref_scroll
    assert any(action[0] == "scroll_into_view" for action in page.actions)
    with pytest.raises(ValueError, match="either ref"):
        await backend.dispatch({"action": "scroll", "ref": "e2", "direction": "down"})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "scroll", "direction": "sideways"})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "scroll", "direction": "up", "amount": 99})

    waited_text = await backend.dispatch({"action": "wait", "text": "Submit", "timeout_ms": 100})
    waited_text_null = await backend.dispatch(
        {"action": "wait", "text": "Submit", "timeout_ms": None}
    )
    assert "Found text 'Submit'" in waited_text_null
    assert "Found text 'Submit'" in waited_text
    assert any(action[0] == "get_by_text" for action in page.actions)
    assert any(
        action[0] == "filter" and action[2] == {"visible": True}
        for action in page.actions
    )
    waited_ref = await backend.dispatch({"action": "wait", "ref": "e2"})
    assert "Element [e2]" in waited_ref
    waited_delay = await backend.dispatch({"action": "wait", "timeout_ms": 1})
    assert "Waited 1 ms" in waited_delay
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "wait", "text": "a", "ref": "e2"})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "wait", "text": "  "})


async def test_interaction_tools() -> None:
    backend, manager = _backend()
    page = manager.active_page

    clicked = await backend.dispatch(
        {"action": "click", "ref": "[ref=e2]", "button": "right", "double": True}
    )
    assert "Clicked [e2]" in clicked
    click_call = next(action for action in page.actions if action[0] == "click")
    assert click_call[2]["button"] == "right"
    assert click_call[2]["click_count"] == 2
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "click", "ref": "e2", "button": "side"})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "click", "ref": "bad ref!"})

    await backend.dispatch({"action": "type", "ref": "ref=e2", "text": "hello"})
    assert any(action[0] == "fill" and action[2] == "hello" for action in page.actions)
    starts_before_append = len(page.actions)
    await backend.dispatch(
        {"action": "type", "ref": "e2", "text": " more", "clear": False, "submit": True}
    )
    append_actions = [action[0] for action in page.actions[starts_before_append:]]
    assert "focus" in append_actions
    assert "locator_evaluate" in append_actions
    assert "click" not in append_actions
    assert any(action[0] == "press_sequentially" for action in page.actions)
    assert any(action[0] == "keyboard_press" and action[1] == "Enter" for action in page.actions)
    await backend.dispatch({"action": "type", "ref": "e2", "text": ""})
    assert any(action[0] == "fill" and action[2] == "" for action in page.actions)

    pressed = await backend.dispatch({"action": "press", "key": "Escape"})
    assert "Pressed Escape" in pressed
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "press", "key": ""})

    hovered = await backend.dispatch({"action": "hover", "ref": "e2"})
    assert "Hovered [e2]" in hovered
    assert any(action[0] == "hover" for action in page.actions)

    selected = await backend.dispatch({"action": "select", "ref": "e2", "value": "B"})
    assert "Selected 1 option" in selected
    select_call = next(action for action in page.actions if action[0] == "select_option")
    assert select_call[2]["label"] == "B"
    multi = await backend.dispatch(
        {"action": "select", "ref": "e2", "values": ["A", "B"], "by": "value"}
    )
    assert "Selected 2 options" in multi
    select_call = [a for a in page.actions if a[0] == "select_option"][-1]
    assert select_call[2]["value"] == ["A", "B"]
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "select", "ref": "e2", "value": "A", "values": ["B"]})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "select", "ref": "e2"})
    with pytest.raises(ValueError):
        await backend.dispatch({"action": "select", "ref": "e2", "value": "A", "by": "index"})


async def test_click_modifiers_type_delay_and_wait_conditions() -> None:
    backend, manager = _backend()
    page = manager.active_page

    out = await backend.dispatch(
        {
            "action": "click",
            "ref": "e2",
            "modifiers": ["Control", "Shift", "Control"],
        }
    )
    assert "Clicked [e2]" in out
    click_call = [action for action in page.actions if action[0] == "click"][-1]
    assert click_call[2]["modifiers"] == ["Control", "Shift"]
    with pytest.raises(ValueError, match="modifiers"):
        await backend.dispatch(
            {"action": "click", "ref": "e2", "modifiers": "Control"}
        )
    with pytest.raises(ValueError, match="modifiers"):
        await backend.dispatch(
            {"action": "click", "ref": "e2", "modifiers": ["Super"]}
        )

    await backend.dispatch(
        {"action": "type", "ref": "e2", "text": "abc", "delay_ms": 25}
    )
    assert any(action[0] == "fill" and action[2] == "" for action in page.actions)
    typed = [action for action in page.actions if action[0] == "press_sequentially"][-1]
    assert typed[3]["delay"] == 25
    with pytest.raises(ValueError, match="delay_ms"):
        await backend.dispatch(
            {"action": "type", "ref": "e2", "text": "a", "delay_ms": 501}
        )

    url_out = await backend.dispatch(
        {"action": "wait", "url_contains": "/dashboard", "timeout_ms": 123}
    )
    assert "URL contains '/dashboard'" in url_out
    wait_url = [action for action in page.actions if action[0] == "wait_for_url"][-1]
    assert getattr(wait_url[1], "pattern", "") == "/dashboard"
    assert wait_url[2]["timeout"] == 123

    load_out = await backend.dispatch(
        {"action": "wait", "load_state": "networkidle", "timeout_ms": 456}
    )
    assert "networkidle" in load_out
    assert any(
        action[0] == "wait_for_load_state" and action[1] == "networkidle"
        for action in page.actions
    )

    ref_out = await backend.dispatch(
        {"action": "wait", "ref": "e2", "state": "hidden"}
    )
    assert ref_out == "Element [e2] is hidden."
    assert any(
        action[0] == "wait_for" and action[2]["state"] == "hidden"
        for action in page.actions
    )

    for bad in (
        {"action": "wait", "text": "x", "url_contains": "y"},
        {"action": "wait", "url_contains": " "},
        {"action": "wait", "load_state": "bad"},
        {"action": "wait", "state": "hidden"},
        {"action": "wait", "ref": "e2", "state": "bad"},
    ):
        with pytest.raises(ValueError):
            await backend.dispatch(bad)


async def test_browser_unavailable_errors() -> None:
    backend, _manager = _backend(FakeManager([], error="Download Chromium first."))
    with pytest.raises(RuntimeError, match="Download Chromium first"):
        await backend.dispatch({"action": "snapshot"})


def test_browser_tool_formatting_and_approval() -> None:
    args = {"action": "navigate", "url": "https://example.com/a/very/long/path", "new_tab": True}
    assert "new tab" in tool_summary("browser", args)
    assert tool_summary("browser", {"action": "reload"}) == "reload"
    assert tool_summary("browser", {"action": "tabs_select", "index": 2}) == "select #2"
    assert (
        tool_summary("browser", {"action": "click", "ref": "e2", "double": True})
        == "e2 · double"
    )
    assert (
        tool_summary("browser", {"action": "type", "ref": "e2", "text": "abc"})
        == "e2 · abc"
    )
    assert tool_summary("browser", {"action": "press", "key": "Enter"}) == "Enter"
    assert (
        tool_summary("browser", {"action": "select", "ref": "e2", "values": ["A", "B"]})
        == "e2 · A, B"
    )
    assert tool_summary("browser", {"action": "wait", "text": "Done"}) == "text Done"
    assert tool_summary("browser", {"action": "scroll", "ref": "e1"}) == "to e1"
    assert (
        tool_summary(
            "browser", {"action": "snapshot", "offset": 1400, "interactive_only": True}
        )
        == "interactive elements from char 1400"
    )
    assert (
        tool_summary(
            "browser", {"action": "snapshot", "interactive_only": False}
        )
        == "full page"
    )

    activity = ActivitySnapshot(stream_tool="browser", stream_chars=50)
    assert activity_headline(activity) == ("Using browser", "")


def test_browser_action_registry_matches_schema_and_helpers() -> None:
    from on_core._internal_browser_use.actions import (
        ACTION_NAMES,
        ACTION_SPECS,
        BROWSER_TOOL_DESCRIPTION,
        BROWSER_TOOL_PARAMETERS,
        action_is_read_only,
    )
    from on_desktop.browser.formatting import (
        browser_action_summary,
        browser_action_target,
    )

    props = BROWSER_TOOL_PARAMETERS["properties"]
    assert isinstance(props, dict)
    assert props["action"]["enum"] == list(ACTION_NAMES)
    for spec in ACTION_SPECS.values():
        assert spec.name in ACTION_NAMES
        for param in spec.params:
            assert param in props
        assert spec.name in BROWSER_TOOL_DESCRIPTION
    assert action_is_read_only({"action": "snapshot"}) is True
    assert action_is_read_only({"action": "click"}) is False
    assert action_is_read_only({"action": "unknown"}) is False
    assert (
        browser_action_summary({"action": "tabs_new", "url": "https://x.test"})
        == "new · https://x.test"
    )
    assert browser_action_target({"action": "tabs_list"}) == "tabs list"
    assert (
        browser_action_target({"action": "tabs_new", "url": "https://x.test"})
        == "tabs new · https://x.test"
    )
    assert (
        browser_action_target({"action": "tabs_select", "index": 2})
        == "tabs select · #2"
    )


async def test_browser_tools_end_to_end_through_turn(tmp_path: Path) -> None:
    import json

    from conftest import FakeLLM

    manager = FakeManager()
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
                                "name": "browser",
                                "arguments": '{"action": "snapshot"}',
                            },
                        }
                    ],
                },
                {"prompt_tokens": 10, "completion_tokens": 5},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "Page checked."},
                {"prompt_tokens": 20, "completion_tokens": 3},
                "stop",
            ),
        ]
    )
    async with Engine(tmp_path / "data") as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        engine._browser_tool = BrowserToolRuntime(manager)  # type: ignore[arg-type]
        session = engine.create_browser_session()
        _browser_runtime(engine, session).llm_client = fake
        await session.start()
        try:
            answer = await session.submit("Check the page")
            assert answer == "Page checked."
            tool_messages = [
                m for m in fake.requests[1] if m.get("role") == "tool"
            ]
            assert tool_messages and "[ref=e2]" in str(tool_messages[-1].get("content"))
            assert manager.active_page.actions
        finally:
            await session.close()
    assert json is not None

async def test_browser_tool_schema_fixed_at_session_creation(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine(tmp_path / "data") as engine:
        normal = engine.create_session(ws)
        before = tuple(
            schema["function"]["name"]
            for schema in normal._session_orchestrator._tool_schemas
        )
        assert "browser" not in normal._session_orchestrator.tools

        browser = engine.create_browser_session()
        browser_runtime = _browser_runtime(engine, browser)
        assert set(browser_runtime.tools) == {"browser"}
        browser_before = tuple(
            schema["function"]["name"]
            for schema in browser_runtime._tool_schemas
        )
        assert browser_before == ("browser",)

        # Normal sessions never gain the browser tool; browser sessions keep
        # their fixed single-tool schema.
        assert tuple(
            schema["function"]["name"]
            for schema in normal._session_orchestrator._tool_schemas
        ) == before
        assert "browser" not in normal._session_orchestrator.tools
        assert tuple(
            schema["function"]["name"]
            for schema in browser_runtime._tool_schemas
        ) == browser_before
        await browser.close()
        await normal.close()

async def test_unified_browser_validation_and_dispatch(tmp_path: Path) -> None:
    from on_core._internal.loop.tool_dispatch import validate_tool_args

    ws = tmp_path / "ws"
    ws.mkdir()
    manager = FakeManager()
    backend = BrowserToolRuntime(manager)  # type: ignore[arg-type]
    async with Engine(tmp_path / "data") as engine:
        engine._browser_tool = backend
        session = engine.create_browser_session()
        runtime = _browser_runtime(engine, session)
        tool = runtime.tools["browser"]

        assert validate_tool_args(tool, "browser", {}, ws) is not None
        assert validate_tool_args(tool, "browser", {"action": "fly"}, ws) is not None
        assert (
            validate_tool_args(tool, "browser", {"action": "click"}, ws) is not None
        )
        assert (
            validate_tool_args(
                tool, "browser", {"action": "click", "ref": "e1", "url": "https://x"}, ws
            )
            is not None
        )
        assert (
            validate_tool_args(
                tool, "browser", {"action": "navigate", "url": "file:///etc/passwd"}, ws
            )
            is not None
        )
        assert (
            validate_tool_args(
                tool, "browser", {"action": "wait", "text": "x", "ref": "e1"}, ws
            )
            is not None
        )
        assert (
            validate_tool_args(tool, "browser", {"action": "tabs_select"}, ws) is not None
        )
        assert validate_tool_args(tool, "browser", {"action": "snapshot"}, ws) is None
        assert (
            validate_tool_args(tool, "browser", {"action": "type", "ref": "e1", "text": ""}, ws)
            is None
        )

        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "navigate", "url": "example.com", "new_tab": None},
            call_id="n1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "URL: https://example.com" in result
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "snapshot", "offset": None},
            call_id="s1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Title: Test page" in result
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "tabs_list"},
            call_id="l1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "https://example.com" in result or "http://localhost:3000/" in result
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "click", "ref": "e2"},
            call_id="c1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Clicked [e2]" in result
        assert manager.active_page.actions
        await session.close()

async def test_browser_tool_permissions_and_plan_mode_capability(tmp_path: Path) -> None:
    from on_core._internal.guards.permissions_decision import (
        build_tool_permission_request,
        decide_tool_permission,
    )
    from on_core._internal.state.types import ApprovalMode, ToolCapability, ToolPermission

    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine(tmp_path / "data") as engine:
        normal = engine.create_session(ws)
        assert "browser" not in normal._session_orchestrator.tools
        session = engine.create_browser_session()
        browser_tool = _browser_runtime(engine, session).tools["browser"]

        snapshot_req = build_tool_permission_request(
            browser_tool, {"action": "snapshot"}, ws
        )
        assert snapshot_req.capability is ToolCapability.BROWSER
        assert (
            decide_tool_permission(
                snapshot_req,
                approval=ApprovalMode.AUTO,
                web_search_enabled=False,
            ).result
            is ToolPermission.ALLOW
        )
        action_req = build_tool_permission_request(
            browser_tool, {"action": "click", "ref": "e1"}, ws
        )
        assert action_req.capability is ToolCapability.BROWSER
        assert (
            decide_tool_permission(
                action_req,
                approval=ApprovalMode.AUTO,
                web_search_enabled=False,
            ).result
            is ToolPermission.ALLOW
        )
        # Browser Use sessions are fixed to auto approval; plan mode does not
        # apply to their browser tool. Host-tool capability classes are gone.
        assert not hasattr(ToolCapability, "HOST_ACTION")
        assert not hasattr(ToolCapability, "HOST_READ")
        assert not hasattr(engine, "register_host_tool")
        assert session.snapshot().reasoning_effort == "medium"
        await session.close()
        await normal.close()

async def test_navigate_new_tab_surfaces_manager_navigation_error() -> None:
    manager = FakeManager()
    manager.error = "Navigation warning: unreachable"
    backend, _ = _backend(manager)
    with pytest.raises(RuntimeError, match="unreachable"):
        await backend.dispatch(
            {"action": "navigate", "url": "https://example.com", "new_tab": True}
        )
    manager.error = "Navigation warning: unreachable"
    with pytest.raises(RuntimeError, match="unreachable"):
        await backend.dispatch({"action": "tabs_new", "url": "https://example.com"})


async def test_browser_manager_cold_launch_uses_about_blank(tmp_path: Path) -> None:
    from on_core._internal_browser_use.manager import BrowserManager

    manager = BrowserManager(tmp_path / "browser")
    launched: list[str | None] = []

    async def fake_launch(url: str | None = None, **_kwargs: object) -> FakePage:
        launched.append(url)
        return FakePage(url="about:blank")

    manager.launch = fake_launch  # type: ignore[method-assign]
    page = await manager.ensure_running()
    assert isinstance(page, FakePage)
    assert launched == ["about:blank"]


def test_browser_ux_helpers_and_dialogs() -> None:
    from on_desktop.browser import BrowserUseView
    from on_desktop.browser.dialogs import build_clear_browser_dialog
    from on_desktop.formatting import browser_display_name, partial_tool_action, tool_target
    from on_desktop.state.ui_state import BrowserSnapshot, BrowserTab

    assert browser_display_name("browser", {"action": "navigate"}) == "browser · navigate"
    assert browser_display_name("browser", {"action": "tabs_select"}) == "browser · tabs select"
    assert browser_display_name("browser", {}) == "browser"
    assert browser_display_name("read", {"path": "a.py"}) == "read"

    assert partial_tool_action('{"action": "navigate", "url": "https://ex') == "navigate"
    assert partial_tool_action('{"url": "https://ex') == ""

    assert tool_target("browser", {"action": "snapshot"}) == "snapshot"
    assert tool_target("browser", {"action": "tabs_list"}) == "tabs list"
    assert tool_target("browser", {"action": "click", "ref": "e5"}) == "click · e5"
    assert (
        tool_target("browser", {"action": "navigate", "url": "https://example.com"})
        == "navigate · https://example.com"
    )
    assert activity_headline(
        ActivitySnapshot(stream_tool="browser", stream_path="click")
    ) == ("Browser · click", "")

    palette = build_palette("dark")
    clear_dlg = build_clear_browser_dialog(
        palette,
        profile_size="12.3 MB",
        running=True,
        on_cancel=lambda: None,
        on_confirm=lambda: None,
    )
    assert clear_dlg.title.value == "Clear all Chromium data?"

    from on_desktop.browser.use_view import _friendly_notice

    assert _friendly_notice("[Download blocked] report.pdf") == (
        "Download blocked: report.pdf"
    )
    assert _friendly_notice('[Dialog dismissed] alert: "Saved"') == (
        'Alert dismissed: "Saved"'
    )
    assert _friendly_notice("Chromium downloaded and ready") == (
        "Chromium downloaded and ready"
    )

    import inspect

    from on_desktop.config import DesktopConfig
    from on_desktop.ui.composer import ComposerView
    from on_desktop.ui.sidebar import SidebarView

    default_cfg = DesktopConfig()
    assert not hasattr(default_cfg, "browser_use_enabled")
    loaded_cfg = DesktopConfig.from_mapping({"browser_use_enabled": True})
    assert not hasattr(loaded_cfg, "browser_use_enabled")
    assert "browser_use_enabled" not in loaded_cfg.to_mapping()

    assert "browser_snapshot" in inspect.signature(SidebarView.__wrapped__).parameters
    composer_params = inspect.signature(ComposerView.__wrapped__).parameters
    assert "browser_snapshot" not in composer_params
    assert "browser_available" not in composer_params
    assert "browser_enabled" not in composer_params
    assert "on_browser" not in composer_params

    use_params = inspect.signature(BrowserUseView.__wrapped__).parameters
    assert "transcript" in use_params
    assert "model_name" in use_params
    assert "effort" in use_params
    assert "snapshot" in use_params
    assert "on_send" in use_params
    assert "on_new_session" in use_params
    assert "workspace_name" not in use_params
    assert "websites" not in use_params
    assert isinstance(
        BrowserSnapshot(
            installed=True,
            running=True,
            current_url="https://example.com",
            tabs=(BrowserTab(index=0, url="https://example.com", title="Example", active=True),),
        ),
        BrowserSnapshot,
    )


def test_headless_render_browser_view_and_composer_layout() -> None:
    from flet.components.component import Component, Renderer

    from on_desktop.browser import BrowserUseView
    from on_desktop.browser.use_view import (
        _BrowserPanel,
        _BrowserUseComposer,
        _BrowserUseInput,
        _MiniTranscript,
    )
    from on_desktop.state.transcript import Transcript
    from on_desktop.state.ui_state import ActivitySnapshot, BrowserSnapshot, BrowserTab
    from on_desktop.ui.composer import ComposerView

    palette = build_palette("light")

    def walk(control: object, bucket: dict[str, list[str]]) -> None:
        if control is None:
            return
        if isinstance(control, (list, tuple)):
            for item in control:
                walk(item, bucket)
            return
        data = getattr(control, "data", None)
        if isinstance(data, str):
            bucket["data"].append(data)
        value = getattr(control, "value", None)
        if isinstance(value, str) and value:
            bucket["texts"].append(value)
        for attr in ("content", "controls"):
            child = getattr(control, attr, None)
            if isinstance(child, (list, tuple)):
                for item in child:
                    walk(item, bucket)
            elif child is not None:
                walk(child, bucket)

    snapshots = (
        BrowserSnapshot(playwright_available=False),
        BrowserSnapshot(installed=False),
        BrowserSnapshot(installed=False, installing=True, download_progress=0.5),
        BrowserSnapshot(installed=True, chromium_version="145"),
        BrowserSnapshot(
            installed=True,
            running=True,
            chromium_version="145",
            current_url="https://example.com",
            tabs=(BrowserTab(index=0, url="https://example.com", title="Example", active=True),),
        ),
        BrowserSnapshot(
            installed=True,
            running=True,
            navigating=True,
            current_url="https://example.com",
            tabs=(BrowserTab(index=0, url="https://example.com", title="Example", active=True),),
        ),
    )
    for snapshot in snapshots:
        comp = Component(
            BrowserUseView.__wrapped__,
            (),
            {
                "palette": palette,
                "snapshot": snapshot,
                "transcript": Transcript([]),
                "configured": True,
                "connections": (),
            },
        )
        rendered = Renderer(comp).render(comp.fn, *comp.args, **comp.kwargs)
        assert rendered is not None

    composer_kwargs = dict(
        palette=palette,
        activity=ActivitySnapshot(),
        usage=None,
        busy=False,
        configured=True,
        agent_names=("auto",),
        agent_name="auto",
        effort="medium",
        web_search_enabled=True,
        seed_nonce=0,
        seed_text="",
        on_send=lambda: None,
        on_stop=lambda: None,
        on_agent=lambda _n: None,
        on_effort=lambda _e: None,
        on_web_search=lambda _v: None,
        on_change=lambda _t: None,
        register_input=lambda _f: None,
        workspace_name="demo",
        workspace_path="/tmp/demo",
    )
    comp = Component(ComposerView.__wrapped__, (), composer_kwargs)
    rendered = Renderer(comp).render(comp.fn, *comp.args, **comp.kwargs)
    found: dict[str, list[str]] = {"data": [], "texts": []}
    walk(rendered, found)
    assert "composer-web-toggle" in found["data"]
    assert "composer-browser-toggle" not in found["data"]
    assert "Search" in found["texts"]
    assert "Browser Use" not in found["texts"]

    use_comp = Component(
        BrowserUseView.__wrapped__,
        (),
        {
            "palette": palette,
            "snapshot": BrowserSnapshot(
                installed=True,
                running=True,
                current_url="https://example.com",
            ),
            "transcript": Transcript([]),
            "configured": True,
            "connections": (),
        },
    )
    use_rendered = Renderer(use_comp).render(
        use_comp.fn, *use_comp.args, **use_comp.kwargs
    )
    use_found: dict[str, list[str]] = {"data": [], "texts": []}
    walk(use_rendered, use_found)
    assert "browser-use-page" in use_found["data"]
    assert "browser-use-header" in use_found["data"]
    assert "browser-use-transcript" in use_found["data"]

    # The management panel is embedded in the independent Browser Use page.
    mgmt_comp = Component(
        _BrowserPanel.__wrapped__,
        (),
        {
            "palette": palette,
            "snapshot": BrowserSnapshot(
                installed=True,
                running=True,
                current_url="https://example.com",
                tabs=(
                    BrowserTab(
                        index=0,
                        url="https://example.com",
                        title="Example",
                        active=True,
                    ),
                ),
            ),
            "on_install": None,
            "on_cancel_install": None,
            "on_launch": None,
            "on_navigate": None,
            "on_back": None,
            "on_forward": None,
            "on_reload": None,
            "on_home": None,
            "on_new_tab": None,
            "on_activate_tab": None,
            "on_close_tab": None,
            "on_focus": None,
            "on_close_browser": None,
            "on_clear_data": None,
            "on_open_profile_folder": None,
            "on_open_browsers_folder": None,
        },
    )
    mgmt_rendered = Renderer(mgmt_comp).render(
        mgmt_comp.fn, *mgmt_comp.args, **mgmt_comp.kwargs
    )
    mgmt_found: dict[str, list[str]] = {"data": [], "texts": []}
    walk(mgmt_rendered, mgmt_found)
    assert "browser-management" in mgmt_found["data"]
    assert "browser-address-input" in mgmt_found["data"]
    assert "browser-tab-0" in mgmt_found["data"]

    composer_comp = Component(
        _BrowserUseComposer.__wrapped__,
        (),
        {
            "palette": palette,
            "max_input_lines": 4,
            "seed_nonce": 0,
            "seed_text": "",
            "busy": False,
            "configured": True,
            "connection_name": "",
            "model_name": "",
            "context_window": 300_000,
            "connections": (),
            "effort": "medium",
            "effort_choices": ("none", "low", "medium", "high", "xhigh", "max"),
            "on_open_model_picker": None,
            "on_effort": lambda _e: None,
            "on_send": lambda: None,
            "on_stop": lambda: None,
            "register_input": None,
        },
    )
    composer_rendered = Renderer(composer_comp).render(
        composer_comp.fn, *composer_comp.args, **composer_comp.kwargs
    )
    chip_found: dict[str, list[str]] = {"data": [], "texts": []}
    walk(composer_rendered, chip_found)
    assert "browser-use-model-chip" in chip_found["data"]
    assert "browser-use-effort-chip" in chip_found["data"]
    assert "browser-use-input" in chip_found["data"]
    assert "browser-use-send" in chip_found["data"]

    # Real App wiring passes register_input; this must render the input field.
    input_comp = Component(
        _BrowserUseInput.__wrapped__,
        ("", palette, 6, lambda: None, lambda _f: None),
        {},
    )
    input_rendered = Renderer(input_comp).render(
        input_comp.fn, *input_comp.args, **input_comp.kwargs
    )
    assert input_rendered.data == "browser-use-input"

    mini_comp = Component(
        _MiniTranscript.__wrapped__,
        (),
        {
            "transcript": Transcript([]),
            "palette": palette,
            "busy": False,
            "configured": True,
            "empty_text": "Select a model below to start.",
        },
    )
    mini_rendered = Renderer(mini_comp).render(
        mini_comp.fn, *mini_comp.args, **mini_comp.kwargs
    )
    mini_found: dict[str, list[str]] = {"data": [], "texts": []}
    walk(mini_rendered, mini_found)
    assert "browser-use-empty" in mini_found["data"]
    assert "Ask Browser Use to do something on the web." in mini_found["texts"]

def test_dir_size_bytes_counts_nested_files(tmp_path: Path) -> None:
    from on_core._internal_browser_use.manager import _dir_size_bytes

    root = tmp_path / "profile"
    (root / "nested").mkdir(parents=True)
    (root / "a.bin").write_bytes(b"1234")
    (root / "nested" / "b.bin").write_bytes(b"123456")
    assert _dir_size_bytes(root) == 10
    assert _dir_size_bytes(tmp_path / "missing") == 0


async def test_finish_action_handles_replaced_and_closed_pages() -> None:
    first = FakePage(url="https://a.test/", title="A")
    replacement = FakePage(url="https://b.test/", title="B")

    class ReplaceManager(FakeManager):
        def __init__(self) -> None:
            super().__init__([first])
            self.replaced = False

        @property
        def pages(self) -> tuple[FakePage, ...]:
            if self.replaced:
                return (replacement,)
            return (first,)

        async def sync_tabs(self) -> None:
            self.replaced = True
            self.active_page = replacement

    backend = BrowserToolBackend(ReplaceManager(), settle_seconds=0.0)  # type: ignore[arg-type]
    result = await backend._finish_action(first, pages_before=(first,))
    assert result is replacement

    class ClosingPage(FakePage):
        async def close(self) -> None:
            self.closed = True

    closing = ClosingPage()
    closing_backend, closing_manager = _backend(FakeManager([closing]))
    replacement2 = FakePage(url="https://c.test/", title="C")

    class ClosingManager(FakeManager):
        def __init__(self) -> None:
            super().__init__([closing])
            self.swapped = False

        @property
        def pages(self) -> tuple[FakePage, ...]:
            return (replacement2,) if self.swapped else (closing,)

        async def sync_tabs(self) -> None:
            self.swapped = True
            self.active_page = replacement2

    closing_backend = BrowserToolBackend(ClosingManager(), settle_seconds=0.0)  # type: ignore[arg-type]
    closing.closed = True
    result = await closing_backend._finish_action(closing, pages_before=(closing,))
    assert result is replacement2


async def test_type_delay_timeout_scales_with_length_and_empty_snapshot_offset() -> None:
    backend, manager = _backend()
    page = manager.active_page
    long_text = "x" * 30
    await backend.dispatch(
        {"action": "type", "ref": "e2", "text": long_text, "delay_ms": 500}
    )
    typed = [action for action in page.actions if action[0] == "press_sequentially"][-1]
    assert typed[3]["delay"] == 500
    assert typed[3]["timeout"] >= 25_000

    snap = "abcd"
    page._snapshot = snap
    out = await backend.dispatch(
        {"action": "snapshot", "interactive_only": False, "offset": len(snap)}
    )
    assert "(end of snapshot)" in out


async def test_failed_action_includes_recorded_browser_events() -> None:
    class EventFailManager(FakeManager):
        def __init__(self) -> None:
            super().__init__()
            self._events = ['[Dialog dismissed] alert: "Saved"']

        def consume_events(self) -> tuple[str, ...]:
            out = tuple(self._events)
            self._events.clear()
            return out

    class FailingClickPage(FakePage):
        def get_by_ref(self, ref: str) -> FakeLocator:
            class FailingLocator(FakeLocator):
                async def click(self, **kwargs: object) -> None:
                    raise TimeoutError("click failed")
            return FailingLocator(self, ref)

    manager = EventFailManager()
    manager._pages = [FailingClickPage()]
    manager.active_page = manager._pages[0]
    backend = BrowserToolBackend(manager, settle_seconds=0.0)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="Dialog dismissed"):
        await backend.dispatch({"action": "click", "ref": "e2"})


def test_format_helpers_path_and_bytes() -> None:
    from on_core._internal_browser_use.urls import format_bytes as browser_bytes
    from on_desktop.formatting import format_bytes, format_workspace

    home = Path.home()
    assert format_workspace(home) == "~"
    assert format_workspace(home / "project") == "~/project"
    sibling = home.with_name(home.name + "2") / "project"
    assert format_workspace(sibling) == str(sibling)
    for value in (0, 820, 1024, 100 * 1024, 5 * 1024**3):
        assert format_bytes(value) == browser_bytes(value)
    assert format_bytes(5 * 1024**3) == "5.0 GB"


def test_composer_input_up_down_flag_follows_suggestions() -> None:
    from flet.components.component import Component, Renderer

    from on_desktop.ui.composer import ComposerInput

    palette = build_palette("light")
    for open_state in (False, True):
        args = (
            "",
            palette,
            False,
            8,
            lambda: None,
            lambda _t: None,
            lambda _f: None,
            "Ask…",
            open_state,
        )
        comp = Component(ComposerInput.__wrapped__, args, {})
        field = Renderer(comp).render(comp.fn, *comp.args, **comp.kwargs)
        assert field.ignore_up_down_keys is open_state


async def test_browser_ref_error_includes_snapshot_tip_and_installing_guard() -> None:
    class FailingLocator(FakeLocator):
        async def click(self, **kwargs: object) -> None:
            raise TimeoutError("locator timed out")

    class FailingPage(FakePage):
        def get_by_ref(self, ref: str) -> FakeLocator:
            return FailingLocator(self, ref)

    backend, _ = _backend(FakeManager([FailingPage()]))
    with pytest.raises(RuntimeError, match='browser\\(action="snapshot"\\)'):
        await backend.dispatch({"action": "click", "ref": "e9"})

    class InstallingManager(FakeManager):
        @property
        def snapshot(self) -> SimpleNamespace:
            return SimpleNamespace(installing=True, error="")

    backend_installing, _ = _backend(InstallingManager([]))
    with pytest.raises(RuntimeError, match="still downloading"):
        await backend_installing.dispatch({"action": "snapshot"})


async def test_snapshot_legacy_fallback_and_navigate_error_wrapping() -> None:
    class LegacyPage(FakePage):
        async def aria_snapshot(self, **kwargs: object) -> str:
            if kwargs:
                raise TypeError("mode unsupported")
            self.actions.append(("aria_snapshot_legacy",))
            return 'button "OK" [ref=e1]'

    backend, _ = _backend(FakeManager([LegacyPage()]))
    out = await backend.dispatch({"action": "snapshot"})
    assert '[ref=e1]' in out
    assert "plain_text_fallback" not in out

    class BrokenLegacyPage(FakePage):
        async def aria_snapshot(self, **kwargs: object) -> str:
            if kwargs:
                raise TypeError("mode unsupported")
            raise RuntimeError("legacy aria failed")

    backend_broken, _ = _backend(FakeManager([BrokenLegacyPage()]))
    broken_out = await backend_broken.dispatch(
        {"action": "snapshot", "interactive_only": False}
    )
    assert "Snapshot mode: plain_text_fallback" in broken_out
    assert "fallback text" in broken_out

    class GotoFailPage(FakePage):
        async def goto(self, url: str, **kwargs: object) -> None:
            raise TimeoutError("navigation timed out")

    backend_goto, _ = _backend(FakeManager([GotoFailPage()]))
    with pytest.raises(RuntimeError, match="Could not navigate to https://slow.test"):
        await backend_goto.dispatch(
            {"action": "navigate", "url": "https://slow.test"}
        )


def test_browser_manager_skips_unchanged_snapshot_emissions(tmp_path: Path) -> None:
    from on_core._internal_browser_use.manager import BrowserManager

    manager = BrowserManager(tmp_path / "browser")
    seen: list[object] = []
    manager.set_listener(seen.append)
    first = manager._emit(running=True)
    assert len(seen) == 1
    assert first.running is True
    same = manager._emit(running=True)
    assert same is first
    assert len(seen) == 1
    changed = manager._emit(running=False)
    assert changed is not first
    assert len(seen) == 2


async def test_browser_manager_sync_about_blank_close_failure_and_clear_error(
    tmp_path: Path,
) -> None:
    from on_core._internal_browser_use.manager import BrowserManager
    from on_desktop.state.ui_state import BrowserTab

    manager = BrowserManager(tmp_path / "one")
    page = FakePage(url="about:blank", title="Blank")
    manager._context = SimpleNamespace(pages=[page])  # type: ignore[assignment]
    manager._active_page = page
    await manager._sync_tabs()
    assert manager.snapshot.current_url == "about:blank"

    class CloseFailPage(FakePage):
        async def close(self) -> None:
            raise RuntimeError("blocked by page")

    failing = CloseFailPage(url="https://x.test/")
    manager._context = SimpleNamespace(pages=[failing])  # type: ignore[assignment]
    manager._active_page = failing
    assert await manager.close_tab(0) is False
    assert "Could not close tab" in manager.snapshot.error

    clearer = BrowserManager(tmp_path / "two")
    clearer._emit(
        running=True,
        tabs=(BrowserTab(index=0, url="https://x.test/", title="X", active=True),),
        current_url="https://x.test/",
    )

    async def fail_wipe() -> None:
        raise OSError("boom")

    clearer._wipe_profile_dir = fail_wipe  # type: ignore[method-assign]
    await clearer.clear_data()
    assert clearer.snapshot.running is False
    assert clearer.snapshot.tabs == ()
    assert "Could not clear browser data: boom" in clearer.snapshot.error


async def test_browser_blank_snapshot_message() -> None:
    page = FakePage(url="about:blank", title="", snapshot="")
    backend, _ = _backend(FakeManager([page]))
    out = await backend.dispatch({"action": "snapshot"})
    assert "blank page" in out
    assert "navigate" in out


async def test_browser_manager_disables_downloads_and_auto_dismisses_dialogs(
    tmp_path: Path,
) -> None:
    import asyncio

    from on_core._internal_browser_use.manager import BrowserManager, ChromiumDescriptor

    captured_launch_kwargs: dict[str, object] = {}
    handlers: dict[str, object] = {}
    dismissed: list[str] = []
    canceled: list[str] = []

    class FakeDialog:
        type = "confirm"
        message = "Delete this item?"

        async def dismiss(self) -> None:
            dismissed.append(self.message)

    class FakeDownload:
        suggested_filename = "report.pdf"

        async def cancel(self) -> None:
            canceled.append(self.suggested_filename)

    class EventPage(FakePage):
        main_frame = object()

        def on(self, event: str, callback: object) -> None:
            handlers[event] = callback

        async def bring_to_front(self) -> None:
            return None

    class FakeContext:
        def __init__(self) -> None:
            self.pages = [EventPage()]

        def on(self, event: str, callback: object) -> None:
            return None

        async def close(self) -> None:
            return None

    class FakeChromium:
        async def launch_persistent_context(self, **kwargs: object) -> FakeContext:
            captured_launch_kwargs.update(kwargs)
            return FakeContext()

    class FakePlaywright:
        chromium = FakeChromium()

        async def stop(self) -> None:
            return None

    class FakePlaywrightCtx:
        async def start(self) -> FakePlaywright:
            return FakePlaywright()

    config_dir = tmp_path / "cfg"
    browsers_dir = config_dir / "browsers" / "chromium-1234"
    exe = browsers_dir / "chrome-mac-arm64" / "Google Chrome for Testing.app" / "Contents" / "MacOS" / "Google Chrome for Testing"  # noqa: E501
    exe.parent.mkdir(parents=True)
    exe.write_text("bin")
    (browsers_dir / "INSTALLATION_COMPLETE").write_text("ok")

    desc = ChromiumDescriptor(
        revision="1234",
        version="123",
        node_executable=Path("node"),
        cli_script=Path("cli.js"),
    )
    manager = BrowserManager(
        config_dir,
        descriptor_provider=lambda: desc,
        playwright_factory=FakePlaywrightCtx,
    )
    await manager.launch("about:blank")
    assert captured_launch_kwargs.get("accept_downloads") is False

    handlers["dialog"](FakeDialog())  # type: ignore[operator]
    handlers["download"](FakeDownload())  # type: ignore[operator]
    await asyncio.sleep(0)

    assert dismissed == ["Delete this item?"]
    assert canceled == ["report.pdf"]
    assert "Download blocked" in manager.snapshot.notice
    assert manager.snapshot.notice_kind == "warning"
    events = manager.consume_events()
    assert events == (
        '[Dialog dismissed] confirm: "Delete this item?"',
        "[Download blocked] report.pdf",
    )
    assert manager.consume_events() == ()

    class EventManager(FakeManager):
        def __init__(self) -> None:
            super().__init__()
            self._events = ['[Dialog dismissed] alert: "Saved"']

        def consume_events(self) -> tuple[str, ...]:
            out = tuple(self._events)
            self._events.clear()
            return out

    backend, _ = _backend(EventManager())
    out = await backend.dispatch({"action": "click", "ref": "e2"})
    assert out.startswith('[Dialog dismissed] alert: "Saved"\n\nClicked [e2].')
    await manager.close()


async def test_action_auto_snapshot_defaults_and_override() -> None:
    interactive_lines = [f'- button "Action {i}" [ref=e{i}]' for i in range(160)]
    filtered_text = "\n".join(interactive_lines)
    filtered_total = len(filtered_text)
    snapshot_text = '- paragraph "' + ("noise " * 700) + '"\n' + filtered_text
    page = FakePage(url="https://example.com", title="Example", snapshot=snapshot_text)
    backend = BrowserToolBackend(FakeManager([page]), settle_seconds=0.0)  # type: ignore[arg-type]

    # navigate previews up to 1,500 chars of interactive elements/landmarks only
    nav = await backend.dispatch({"action": "navigate", "url": "https://example.com"})
    assert "Preview: interactive elements/landmarks only" in nav
    assert "Snapshot characters: 0-" in nav
    assert (
        f"of {filtered_total} filtered ({len(snapshot_text)} total)" in nav
    )
    assert "Call snapshot for full page text." in nav
    assert "Continue with offset=" not in nav
    assert "noise noise" not in nav

    # Default snapshot keeps only interactive elements/landmarks.
    interactive_default = await backend.dispatch({"action": "snapshot"})
    assert "noise noise" not in interactive_default
    assert "[ref=e1]" in interactive_default

    # Explicit full snapshot keeps full page text with a 4,000-char default page.
    full = await backend.dispatch({"action": "snapshot", "interactive_only": False})
    assert "noise noise" in full
    assert "Snapshot characters: 0-" in full
    assert f"of {len(snapshot_text)}" in full
    assert "Continue with offset=" in full
    first_end = int(
        full.split("Snapshot characters: 0-", 1)[1].split(" ", 1)[0]
    )
    assert first_end <= 4000
    assert f"Continue with offset={first_end} for more." in full

    # click / press / select / tabs_select / reload include preview by default
    clicked = await backend.dispatch({"action": "click", "ref": "e2"})
    assert "Clicked [e2]." in clicked
    assert "Snapshot characters: 0-" in clicked
    assert (
        f"of {filtered_total} filtered ({len(snapshot_text)} total)" in clicked
    )

    clicked_no_snap = await backend.dispatch(
        {"action": "click", "ref": "e2", "include_snapshot": False}
    )
    assert "Clicked [e2]." in clicked_no_snap
    assert "Snapshot characters:" not in clicked_no_snap

    pressed = await backend.dispatch({"action": "press", "key": "Enter"})
    assert "Pressed Enter." in pressed
    assert "Snapshot characters:" in pressed

    selected = await backend.dispatch({"action": "select", "ref": "e2", "value": "B"})
    assert "Selected 1 option" in selected
    assert "Snapshot characters:" in selected

    reloaded = await backend.dispatch({"action": "reload"})
    assert "Browser reload complete." in reloaded
    assert "Snapshot characters:" in reloaded

    tab_selected = await backend.dispatch({"action": "tabs_select", "index": 1})
    assert "Selected tab 1." in tab_selected
    assert "Snapshot characters:" in tab_selected

    # type(submit=False) and hover skip snapshot by default
    typed = await backend.dispatch({"action": "type", "ref": "e2", "text": "abc"})
    assert "Typed 3 characters into [e2]." in typed
    assert "Snapshot characters:" not in typed

    typed_submit = await backend.dispatch(
        {"action": "type", "ref": "e2", "text": "abc", "submit": True}
    )
    assert "and submitted." in typed_submit
    assert "Snapshot characters:" in typed_submit

    hovered = await backend.dispatch({"action": "hover", "ref": "e2"})
    assert hovered == "Hovered [e2]."

    hovered_snap = await backend.dispatch(
        {"action": "hover", "ref": "e2", "include_snapshot": True}
    )
    assert "Hovered [e2]." in hovered_snap
    assert "Snapshot characters:" in hovered_snap

    # Snapshot failure after a succeeded click degrades gracefully.
    class NoSnapPage(FakePage):
        async def aria_snapshot(self, **kwargs: object) -> str:
            raise RuntimeError("page closed")

        async def inner_text(self, selector: str, **kwargs: object) -> str:
            raise RuntimeError("body unavailable")

    backend_fail = BrowserToolBackend(FakeManager([NoSnapPage()]), settle_seconds=0.0)  # type: ignore[arg-type]
    res = await backend_fail.dispatch({"action": "click", "ref": "e2"})
    assert "Clicked [e2]." in res
    assert "snapshot unavailable" in res


async def test_browser_use_single_session_runtime_without_lease(tmp_path: Path) -> None:
    from on_core import events

    manager = FakeManager()
    backend = BrowserToolRuntime(manager)  # type: ignore[arg-type]
    async with Engine(tmp_path / "data") as engine:
        engine._browser_tool = backend
        session = engine.create_browser_session()
        await session.start()

        # Pre-tool hooks are generic core hooks; the browser runtime no longer
        # registers its own lease/gating hooks.
        assert engine.hook_events()
        veto = None
        for spec in engine.hook_events():
            if spec.name == "pre_tool_use":
                assert spec.veto is True
        ev = events.PreToolUseHookEvent(
            session.session_id, "browser", {"action": "snapshot"}, "c1"
        )
        assert ev.name == "browser"
        assert veto is None

        runtime = _browser_runtime(engine, session)
        result = await call_tool_function(
            runtime.tools,
            "browser",
            {"action": "snapshot"},
            call_id="c1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "Title: Test page" in result
        await session.close()

async def test_snapshot_filters_fallback_mode_and_console_errors(tmp_path: Path) -> None:
    sample = "\n".join(
        [
            "- heading \"Dashboard\"",
            "- paragraph \"noise line 1\"",
            "- paragraph \"noise line 2\"",
            "- paragraph \"noise line 3\"",
            "- button \"Save changes\" [ref=e4]",
            "- paragraph \"footer note\"",
        ]
    )
    page = FakePage(url="https://example.com", title="Dash", snapshot=sample)
    backend = BrowserToolBackend(FakeManager([page]), settle_seconds=0.0)  # type: ignore[arg-type]

    interactive = await backend.dispatch(
        {"action": "snapshot", "interactive_only": True}
    )
    assert "Filter: interactive_only=true" in interactive
    assert 'heading "Dashboard"' in interactive
    assert "[ref=e4]" in interactive
    assert "noise line 1" not in interactive

    queried = await backend.dispatch(
        {"action": "snapshot", "query": "save", "interactive_only": False}
    )
    assert 'Filter: query="save"' in queried
    assert "Save changes" in queried
    assert "noise line 1" not in queried

    no_match = await backend.dispatch({"action": "snapshot", "query": "missing-xyz"})
    assert "no snapshot lines matched" in no_match

    class FallbackPage(FakePage):
        async def aria_snapshot(self, **kwargs: object) -> str:
            raise RuntimeError("aria failed")

    backend_fb = BrowserToolBackend(FakeManager([FallbackPage()]), settle_seconds=0.0)  # type: ignore[arg-type]
    fb_out = await backend_fb.dispatch(
        {"action": "snapshot", "interactive_only": False}
    )
    assert "Snapshot mode: plain_text_fallback" in fb_out
    assert "fallback text" in fb_out

    # Test pageerror / console.error capture (deduped, without overwriting notice).
    from on_core._internal_browser_use.manager import BrowserManager, ChromiumDescriptor

    handlers: dict[str, object] = {}

    class ErrPage(FakePage):
        main_frame = object()

        def on(self, event: str, callback: object) -> None:
            handlers[event] = callback

        async def bring_to_front(self) -> None:
            return None

    class ErrContext:
        def __init__(self) -> None:
            self.pages = [ErrPage()]

        def on(self, event: str, callback: object) -> None:
            return None

        async def close(self) -> None:
            return None

    class ErrChromium:
        async def launch_persistent_context(self, **kwargs: object) -> ErrContext:
            return ErrContext()

    class ErrPlaywright:
        chromium = ErrChromium()

        async def stop(self) -> None:
            return None

    class ErrPwCtx:
        async def start(self) -> ErrPlaywright:
            return ErrPlaywright()

    config_dir = tmp_path / "cfg"
    browsers_dir = config_dir / "browsers" / "chromium-1234"
    exe = browsers_dir / "chrome-mac-arm64" / "Google Chrome for Testing.app" / "Contents" / "MacOS" / "Google Chrome for Testing"  # noqa: E501
    exe.parent.mkdir(parents=True)
    exe.write_text("bin")
    (browsers_dir / "INSTALLATION_COMPLETE").write_text("ok")

    desc = ChromiumDescriptor(
        revision="1234",
        version="123",
        node_executable=Path("node"),
        cli_script=Path("cli.js"),
    )
    manager = BrowserManager(
        config_dir,
        descriptor_provider=lambda: desc,
        playwright_factory=ErrPwCtx,
    )
    await manager.launch("about:blank")

    handlers["pageerror"](RuntimeError("boom"))  # type: ignore[operator]
    handlers["pageerror"](RuntimeError("boom"))  # type: ignore[operator]
    handlers["console"](SimpleNamespace(type="log", text="ignored"))  # type: ignore[operator]
    handlers["console"](SimpleNamespace(type="error", text="HTTP 500"))  # type: ignore[operator]

    # Console/page errors do not spam snapshot.notice.
    assert manager.snapshot.notice == ""
    assert manager.consume_events() == (
        "[Page error] boom",
        "[Console error] HTTP 500",
    )
    await manager.close()


async def test_finish_action_follows_delayed_new_tab_via_watcher() -> None:
    import asyncio

    from on_core._internal_browser_use.manager import NewPageWatcher

    class DelayedTabManager(FakeManager):
        def __init__(self, first: FakePage, second: FakePage) -> None:
            super().__init__([first])
            self._second = second
            self.watcher: NewPageWatcher | None = None

        def watch_new_pages(self) -> NewPageWatcher:
            self.watcher = NewPageWatcher({id(page) for page in self._pages})
            return self.watcher

        async def spawn_later(self) -> None:
            await asyncio.sleep(0.05)
            self._pages.append(self._second)
            self.active_page = self._second
            if self.watcher is not None:
                self.watcher.notify(self._second)

    first = FakePage(url="https://example.com/a", title="A")
    second = FakePage(url="https://example.com/b", title="B")
    manager = DelayedTabManager(first, second)
    backend = BrowserToolBackend(manager)  # type: ignore[arg-type]

    watch = manager.watch_new_pages()
    task = asyncio.create_task(manager.spawn_later())
    try:
        result_page = await backend._finish_action(
            first,
            pages_before=1,
            watch=watch,
            popup_expected=True,
        )
    finally:
        watch.close()
    await task
    assert result_page is second


async def test_click_has_no_fixed_settle_or_tab_poll_sleep() -> None:
    import time

    first = FakePage()
    backend, manager = _backend(FakeManager([first]))
    started = time.monotonic()
    result = await backend.dispatch({"action": "click", "ref": "e2"})
    elapsed = time.monotonic() - started
    assert "Clicked [e2]" in result
    # The old dispatch slept 150ms (tab poll) + 200ms (settle) before snapshot.
    assert elapsed < 0.15
    assert manager.sync_count >= 1


async def test_settle_page_uses_mutation_quiet_probe_and_navigation_retry() -> None:
    from on_core._internal_browser_use.settle import SETTLE_WAIT_JS

    calls: list[tuple[object, object]] = []

    class SettleProbePage(FakePage):
        def __init__(self) -> None:
            super().__init__()
            self.mode = "navigating"

        async def evaluate(self, script: str, arg: object = None):
            self.actions.append(("evaluate", script, arg))
            if script is SETTLE_WAIT_JS:
                calls.append((script, arg))
                if self.mode == "navigating":
                    self.mode = "settled"
                    raise RuntimeError(
                        "Execution context was destroyed, most likely because of a navigation"
                    )
            return {"__onh_settle": True, "settled": True, "waitedMs": 42}

    page = SettleProbePage()
    backend = BrowserToolBackend(FakeManager([page]))  # type: ignore[arg-type]
    await backend._settle_page(page)
    assert len(calls) == 2
    assert calls[0][1] == {"quietMs": 60.0, "maxMs": 300.0}
    assert any(
        action[0] == "wait_for_load_state" and action[1] == "domcontentloaded"
        for action in page.actions
    )


async def test_settle_page_installs_probe_for_documents_without_init_script() -> None:
    from on_core._internal_browser_use.settle import SETTLE_INSTALL_JS, SETTLE_WAIT_JS

    scripts: list[str] = []

    class NoInitPage(FakePage):
        async def evaluate(self, script: str, arg: object = None):
            scripts.append(script)
            if script is SETTLE_WAIT_JS:
                if len([s for s in scripts if s is SETTLE_INSTALL_JS]) == 0:
                    return {"__onh_settle": False}
                return {"__onh_settle": True, "settled": True}
            if script is SETTLE_INSTALL_JS:
                return True
            return {}

    page = NoInitPage()
    backend = BrowserToolBackend(FakeManager([page]))  # type: ignore[arg-type]
    await backend._settle_page(page)
    assert scripts.count(SETTLE_INSTALL_JS) == 1
    assert scripts.count(SETTLE_WAIT_JS) == 2


async def test_include_snapshot_false_still_settles_without_snapshot() -> None:
    page = FakePage()
    backend = BrowserToolBackend(FakeManager([page]))  # type: ignore[arg-type]
    out = await backend.dispatch(
        {"action": "click", "ref": "e2", "include_snapshot": False}
    )
    assert out.startswith("Clicked [e2].")
    assert "Snapshot characters:" not in out
    assert any(action[0] == "evaluate" for action in page.actions)
    assert not any(action[0] == "aria_snapshot" for action in page.actions)


async def test_wait_requires_target_or_explicit_timeout_and_loading_hint() -> None:
    backend, _manager = _backend()
    with pytest.raises(ValueError, match="explicit timeout_ms"):
        await backend.dispatch({"action": "wait"})
    with pytest.raises(ValueError, match="explicit timeout_ms"):
        await backend.dispatch({"action": "wait", "timeout_ms": None})
    waited = await backend.dispatch({"action": "wait", "timeout_ms": 1})
    assert "Waited 1 ms" in waited

    class LoadingPage(FakePage):
        async def evaluate(self, script: str, arg: object = None):
            from on_core._internal_browser_use.settle import SETTLE_WAIT_JS

            self.actions.append(("evaluate", script, arg))
            if script is SETTLE_WAIT_JS:
                return {
                    "__onh_settle": True,
                    "settled": False,
                    "loading": True,
                    "mutated": True,
                }
            return {}

    loading = LoadingPage()
    loading_backend = BrowserToolBackend(FakeManager([loading]))
    out = await loading_backend.dispatch({"action": "click", "ref": "e2"})
    assert "Clicked [e2]" in out
    assert "still loading when this preview was taken" in out


async def test_new_page_watcher_is_woken_by_context_page_event(tmp_path: Path) -> None:
    import asyncio

    from on_core._internal_browser_use.manager import BrowserManager

    manager = BrowserManager(tmp_path / "browser")
    manager._closing = True  # noqa: SLF001 - avoid background tab sync
    watcher = manager.watch_new_pages()
    new_page = FakePage(url="https://new.test/", title="New")

    async def _open_later() -> None:
        await asyncio.sleep(0.02)
        manager._on_context_page(new_page)  # noqa: SLF001

    task = asyncio.create_task(_open_later())
    got = await watcher.wait(1.0)
    await task
    assert got is new_page
    assert manager.active_page is new_page
    watcher.close()
    assert watcher.page is None
    assert manager._page_watchers == []  # noqa: SLF001


async def test_launch_installs_settle_probe_init_script(tmp_path: Path) -> None:
    from on_core._internal_browser_use.manager import BrowserManager, ChromiumDescriptor
    from on_core._internal_browser_use.settle import SETTLE_INSTALL_JS

    installed_scripts: list[str] = []

    class InitContext:
        def __init__(self) -> None:
            self.pages: list[object] = []
            self.handlers: dict[str, object] = {}

        async def add_init_script(self, script: str) -> None:
            installed_scripts.append(script)

        def on(self, event: str, callback: object) -> None:
            self.handlers[event] = callback

        async def new_page(self) -> FakePage:
            page = FakePage()
            self.pages.append(page)
            return page

    page = FakePage()

    class InitContextFactory(InitContext):
        def __init__(self) -> None:
            super().__init__()
            self.pages = [page]

    class Chromium:
        async def launch_persistent_context(self, **kwargs: object) -> InitContext:
            return InitContextFactory()

    class Playwright:
        chromium = Chromium()

        async def stop(self) -> None:
            return None

    class PlaywrightCtx:
        async def start(self) -> Playwright:
            return Playwright()

    config_dir = tmp_path / "cfg"
    browsers_dir = config_dir / "browsers" / "chromium-1234"
    exe = browsers_dir / "chrome-mac-arm64" / "Google Chrome for Testing.app" / "Contents" / "MacOS" / "Google Chrome for Testing"  # noqa: E501
    exe.parent.mkdir(parents=True)
    exe.write_text("bin")
    (browsers_dir / "INSTALLATION_COMPLETE").write_text("ok")
    desc = ChromiumDescriptor(
        revision="1234",
        version="123",
        node_executable=Path("node"),
        cli_script=Path("cli.js"),
    )
    manager = BrowserManager(
        config_dir,
        descriptor_provider=lambda: desc,
        playwright_factory=PlaywrightCtx,
    )
    await manager.launch("about:blank", navigate_existing=False)
    assert installed_scripts == [SETTLE_INSTALL_JS]


async def test_batch1_hardening_regressions(tmp_path: Path) -> None:
    import ast

    from on_core._internal_browser_use.actions import ACTION_NAMES
    from on_core._internal_browser_use.manager import BrowserManager

    # 1. The browser action modules stay self-contained inside core actions.
    actions_dir = (
        Path(__file__).resolve().parent.parent
        / "on_core/_internal_browser_use/actions"
    )
    action_files = sorted(actions_dir.glob("*.py"))
    assert action_files
    for action_file in action_files:
        tree = ast.parse(action_file.read_text(encoding="utf-8"))
        imported_modules = [
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        ]
        assert "manager" not in imported_modules, action_file.name
    base_tree = ast.parse((actions_dir / "_base.py").read_text(encoding="utf-8"))
    base_imports = [
        node.module
        for node in ast.walk(base_tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "urls" in base_imports

    # 2. Stale tab operations fail loudly instead of silently reporting success.
    class VanishingTabManager(FakeManager):
        async def activate_tab(self, index: int) -> bool:
            return False

        async def close_tab(self, index: int) -> bool:
            return False

    backend_vanish = BrowserToolRuntime(VanishingTabManager(), settle_seconds=0.0)
    with pytest.raises(RuntimeError, match="no longer open"):
        await backend_vanish.dispatch({"action": "tabs_select", "index": 1})
    with pytest.raises(RuntimeError, match="no longer open"):
        await backend_vanish.dispatch({"action": "tabs_close", "index": 1})

    # 3. _scroll wraps page.evaluate errors cleanly.
    class ScrollFailPage(FakePage):
        async def evaluate(self, script: str, arg: object = None) -> dict[str, int]:
            raise RuntimeError("execution context destroyed")

    backend_scroll = BrowserToolRuntime(FakeManager([ScrollFailPage()]), settle_seconds=0.0)
    with pytest.raises(RuntimeError, match="Could not scroll page: execution context destroyed"):
        await backend_scroll.dispatch({"action": "scroll", "direction": "down", "amount": 1})

    # 4. _finish_action handles tabs vanishing between count check and lookup.
    class DisappearingPagesManager(FakeManager):
        def __init__(self, page: FakePage) -> None:
            super().__init__([page])
            self._calls = 0

        @property
        def pages(self) -> tuple[FakePage, ...]:
            self._calls += 1
            if self._calls == 1:
                return (self._pages[0], FakePage())
            return ()

    first = FakePage()
    backend_disappear = BrowserToolRuntime(
        DisappearingPagesManager(first),
        settle_seconds=0.0,
    )
    assert await backend_disappear._finish_action(first, pages_before=1) is first

    # 5. The runtime handler map matches the action registry exactly.
    backend_lease = BrowserToolRuntime(FakeManager(), settle_seconds=0.0)
    assert set(backend_lease._handlers) == set(ACTION_NAMES)

    # 6. _on_context_close clears buffered events.
    manager = BrowserManager(tmp_path / "browser")
    manager._recent_events.append("[Page error] stale crash error")
    manager._emit(running=True)
    manager._on_context_close()
    assert manager.consume_events() == ()

async def test_browser_close_action_shuts_down_browser() -> None:
    from on_core._internal_browser_use.actions import action_is_read_only
    from on_desktop.browser.formatting import browser_action_target

    class ClosableManager(FakeManager):
        def __init__(self, pages: list[FakePage]) -> None:
            super().__init__(pages)
            self.closed_calls = 0

        async def close_browser(self) -> None:
            self.closed_calls += 1
            self._pages.clear()
            self.active_page = None

    assert action_is_read_only({"action": "close_browser"}) is False
    assert browser_action_target({"action": "close_browser"}) == "close browser"

    mgr = ClosableManager([FakePage(), FakePage()])
    backend = BrowserToolBackend(mgr, settle_seconds=0.0)
    assert await backend.dispatch({"action": "close_browser"}) == (
        "Closed the built-in browser (profile kept intact)."
    )
    assert mgr.closed_calls == 1
    assert mgr.pages == ()

    # Calling close again when already closed is idempotent.
    assert await backend.dispatch({"action": "close_browser"}) == (
        "The built-in browser is already closed."
    )
    assert mgr.closed_calls == 2

    with pytest.raises(ValueError, match="unexpected parameter"):
        await backend.dispatch({"action": "close_browser", "index": 1})


async def test_snapshot_preview_keeps_ref_children_and_hints_static_pages() -> None:
    sample = "\n".join(
        [
            '- heading "Docs"',
            '- paragraph "' + ("static article text " * 40) + '"',
            '- navigation:',
            '  - link "Guide" [ref=e1]:',
            "    - /url: https://example.com/guide",
            '  - combobox "Country" [ref=e2]:',
            '    - option "United States"',
            '    - option "Canada"',
            '- button "Save" [ref=e3]',
        ]
    )
    page = FakePage(url="https://example.com/docs", title="Docs", snapshot=sample)
    backend = BrowserToolBackend(FakeManager([page]), settle_seconds=0.0)  # type: ignore[arg-type]

    preview = await backend.dispatch({"action": "navigate", "url": "https://example.com/docs"})
    assert "Preview: interactive elements/landmarks only" in preview
    assert "[ref=e1]" in preview
    assert "/url: https://example.com/guide" in preview
    assert 'option "United States"' in preview
    assert 'option "Canada"' in preview
    assert "static article text" not in preview
    assert "Call snapshot for full page text." in preview

    # A static page with no interactive elements still points at snapshot.
    static_page = FakePage(
        url="https://example.com/article",
        title="Article",
        snapshot='- paragraph "Only static text"',
    )
    static_backend = BrowserToolBackend(
        FakeManager([static_page]), settle_seconds=0.0
    )  # type: ignore[arg-type]
    static_preview = await static_backend.dispatch(
        {"action": "click", "ref": "e1"}
    )
    assert "(no interactive elements or landmarks found)" in static_preview
    assert "Call snapshot for full page text." in static_preview

    # Explicit interactive_only snapshot keeps nested metadata for each ref.
    interactive = await backend.dispatch(
        {"action": "snapshot", "interactive_only": True}
    )
    assert "Filter: interactive_only=true" in interactive
    assert "/url: https://example.com/guide" in interactive
    assert 'option "Canada"' in interactive
    assert "static article text" not in interactive


async def test_browser_hook_reports_global_and_session_disabled_messages() -> None:
    class StatusManager(FakeManager):
        def __init__(self) -> None:
            super().__init__()
            self.state = SimpleNamespace(
                error="",
                running=False,
                playwright_available=True,
                installing=False,
                clearing=False,
                installed=False,
                tabs=(),
            )

        @property
        def snapshot(self) -> SimpleNamespace:
            return self.state

    manager = StatusManager()
    runtime = BrowserToolRuntime(manager)  # type: ignore[arg-type]
    assert runtime.status_line() == (
        "browser: Chromium not downloaded (open Browser Use)"
    )
    manager.state.installing = True
    assert runtime.status_line() == "browser: Chromium downloading"
    manager.state.installing = False
    manager.state.clearing = True
    assert runtime.status_line() == "browser: clearing data"
    manager.state.clearing = False
    manager.state.installed = True
    assert runtime.status_line() == "browser: ready"
    manager.state.running = True
    assert runtime.status_line() == "browser: running"
    manager.state.playwright_available = False
    assert runtime.status_line() == "browser: unavailable (Playwright not installed)"

async def test_select_error_guides_custom_dropdowns() -> None:
    class FailingSelectLocator(FakeLocator):
        async def select_option(self, **kwargs: object) -> None:
            raise RuntimeError("Element is not a <select> element")

    page = FakePage()
    page.locators["e2"] = FailingSelectLocator(page, "e2")
    backend = BrowserToolBackend(FakeManager([page]), settle_seconds=0.0)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match=r"native <select>") as excinfo:
        await backend.dispatch({"action": "select", "ref": "e2", "value": "A"})
    assert "custom dropdown" in str(excinfo.value)
    assert "click" in str(excinfo.value)


async def test_sync_active_page_tracks_visible_tab_and_close_neighbor(
    tmp_path: Path,
) -> None:
    from on_core._internal_browser_use.manager import BrowserManager

    class VisibilityPage(FakePage):
        def __init__(self, *, visible: bool, title: str = "") -> None:
            super().__init__(url=f"https://{title.lower()}.test/", title=title)
            self.visible = visible
            self.handlers: dict[str, object] = {}
            self.main_frame = object()

        async def evaluate(self, script: str, arg: object = None):
            if "visibilityState" in script:
                return "visible" if self.visible else "hidden"
            return await super().evaluate(script, arg)

        def on(self, event: str, callback: object) -> None:
            self.handlers[event] = callback

    first = VisibilityPage(visible=False, title="First")
    second = VisibilityPage(visible=True, title="Second")
    manager = BrowserManager(tmp_path / "browser")
    manager._context = SimpleNamespace(pages=[first, second])  # noqa: SLF001
    manager._active_page = first  # noqa: SLF001

    await manager.sync_active_page()
    assert manager.active_page is second

    backend = BrowserToolBackend(manager, settle_seconds=0.0)
    listing = await backend.dispatch({"action": "tabs_list"})
    assert "1. https://first.test/ — First" in listing
    assert "2. https://second.test/ — Second (active)" in listing

    # Closing the active middle tab picks the right neighbor deterministically.
    third = VisibilityPage(visible=False, title="Third")
    middle = VisibilityPage(visible=True, title="Middle")
    manager._context = SimpleNamespace(pages=[first, middle, third])  # noqa: SLF001
    for page in (first, middle, third):
        manager._attach_page(page)
    manager._active_page = middle  # noqa: SLF001
    manager._closing = True  # noqa: SLF001 - avoid background sync in test
    middle.closed = True
    handlers = middle.handlers["close"]
    assert callable(handlers)
    handlers()
    assert manager.active_page is third


async def test_scroll_reports_no_movement_and_viewport_edge() -> None:
    class ScrollStatePage(FakePage):
        def __init__(self, state: dict[str, int]) -> None:
            super().__init__()
            self.state = state

        async def evaluate(self, script: str, arg: object = None):
            self.actions.append(("evaluate", script, arg))
            return dict(self.state)

    page = ScrollStatePage(
        {"before": 900, "y": 900, "height": 2000, "viewport": 800}
    )
    backend = BrowserToolBackend(FakeManager([page]), settle_seconds=0.0)  # type: ignore[arg-type]
    no_move = await backend.dispatch({"action": "scroll", "direction": "down"})
    assert "no movement" in no_move
    assert "inner pane" in no_move

    page.state = {"before": 0, "y": 0, "height": 2000, "viewport": 800}
    top = await backend.dispatch({"action": "scroll", "direction": "top"})
    assert "already at top" in top

    page.state = {"before": 1200, "y": 1200, "height": 2000, "viewport": 800}
    bottom = await backend.dispatch({"action": "scroll", "direction": "down"})
    assert "already at bottom" in bottom


async def test_non_navigate_actions_require_running_page_without_launching() -> None:
    class NoLaunchManager(FakeManager):
        def __init__(self) -> None:
            super().__init__([])
            self.ensure_calls = 0

        async def ensure_running(self) -> FakePage | None:
            self.ensure_calls += 1
            return await super().ensure_running()

    manager = NoLaunchManager()
    backend = BrowserToolBackend(manager, settle_seconds=0.0)  # type: ignore[arg-type]
    for args in (
        {"action": "snapshot"},
        {"action": "scroll", "direction": "down"},
        {"action": "wait", "text": "Ready"},
        {"action": "click", "ref": "e1"},
        {"action": "reload"},
    ):
        with pytest.raises(RuntimeError, match="not running"):
            await backend.dispatch(args)
    assert manager.ensure_calls == 0


async def test_manager_navigation_state_and_history_notice(tmp_path: Path) -> None:
    from on_core._internal_browser_use.manager import BrowserManager

    snapshots = []
    manager = BrowserManager(tmp_path / "browser", on_change=snapshots.append)
    page = FakePage(url="about:blank", title="")
    manager._context = SimpleNamespace(pages=[page])  # noqa: SLF001
    manager._active_page = page  # noqa: SLF001
    manager._emit(installed=True, running=True)  # noqa: SLF001
    snapshots.clear()

    await manager.navigate("https://example.com")
    assert any(snapshot.navigating for snapshot in snapshots)
    assert manager.snapshot.navigating is False

    await manager.go_back()
    assert "No back history available." in manager.snapshot.notice
    assert manager.snapshot.notice_kind == "info"
    assert manager.snapshot.navigating is False


async def test_failed_browser_call_releases_lease_and_notifies_owner_changes() -> None:
    runtime = BrowserToolRuntime(FakeManager([]), settle_seconds=0.0)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="not running"):
        await runtime.dispatch({"action": "snapshot"})
    # A failed action leaves no session/browser ownership state behind; the
    # next action dispatches cleanly against a running page.
    manager = FakeManager()
    ok_runtime = BrowserToolRuntime(manager, settle_seconds=0.0)
    result = await ok_runtime.dispatch({"action": "snapshot"})
    assert "Title: Test page" in result

def test_browser_tool_status_reports_readiness_and_conflicts(tmp_path: Path) -> None:
    async def _run() -> None:
        manager = FakeManager()
        async with Engine(tmp_path / "data") as engine:
            engine._browser_tool = BrowserToolRuntime(manager)  # type: ignore[arg-type]
            session = engine.create_browser_session()
            snapshot = session.snapshot()
            assert snapshot.connection_name == ""
            assert snapshot.model == ""
            assert snapshot.reasoning_effort == "medium"
            assert not hasattr(session, "commands")
            assert not hasattr(session, "skills")
            status = _browser_runtime(engine, session)._render_agent_status()
            assert status.splitlines()[0] == "browser: running"
            assert "cwd:" not in status
            await session.close()

    import asyncio

    asyncio.run(_run())

def test_close_browser_dialog_names_owner() -> None:
    from on_desktop.browser.dialogs import build_close_browser_dialog

    palette = build_palette("dark")
    dialog = build_close_browser_dialog(
        palette,
        agent_label="Research",
        on_cancel=lambda: None,
        on_confirm=lambda: None,
    )
    assert dialog.title.value == "Close Chromium while an agent is browsing?"
    assert "Research" in dialog.content.content.value
