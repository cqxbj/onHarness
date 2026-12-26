"""Tests for built-in tools, line endings, shell executor, and web SSRF guards."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from on_core import Engine
from on_core._internal.actions.tools.controlled._web.fetch import (
    MAX_REDIRECTS,
    _assert_public_host,
    _is_public_address,
    _validate_url,
    fetch_page,
)
from on_core._internal.actions.tools.controlled.edit import edit_file
from on_core._internal.actions.tools.uncontrolled._shell.executor import run_local_shell
from on_core._internal.loop.tool_dispatch import call_tool_function
from on_core._internal.state.constants import MAX_OUTPUT_CHARS


async def test_file_tools_round_trip_and_preserve_crlf(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine() as engine:
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        view = runtime.tool_view()

        await call_tool_function(
            runtime.tools,
            "write",
            {"path": str(ws / "sample.txt"), "content": "one\r\ntwo\r\nthree\r\n"},
            view=view,
            call_id="w1",
            outputs_dir=runtime.outputs_dir,
        )
        read_out = await call_tool_function(
            runtime.tools,
            "read",
            {"path": str(ws / "sample.txt")},
            view=view,
            call_id="r1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "one" in read_out and "two" in read_out

        await call_tool_function(
            runtime.tools,
            "edit",
            {"path": str(ws / "sample.txt"), "oldString": "two", "newString": "TWO"},
            view=view,
            call_id="e1",
            outputs_dir=runtime.outputs_dir,
        )
        raw = (ws / "sample.txt").read_bytes()
        assert raw == b"one\r\nTWO\r\nthree\r\n"

        glob_out = await call_tool_function(
            runtime.tools,
            "glob",
            {"pattern": "*.txt", "path": str(ws)},
            view=view,
            call_id="g1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "sample.txt" in glob_out

        grep_out = await call_tool_function(
            runtime.tools,
            "grep",
            {"pattern": "TWO", "path": str(ws)},
            view=view,
            call_id="gr1",
            outputs_dir=runtime.outputs_dir,
        )
        assert "TWO" in grep_out
        await session.close()


async def test_shell_executor_runs_command_and_times_out(tmp_path: Path) -> None:
    res = await run_local_shell("echo hello-harness", tmp_path, timeout_s=5)
    assert "hello-harness" in res.output
    assert res.exit_code == 0

    timed_out = await run_local_shell("sleep 5", tmp_path, timeout_s=1)
    assert timed_out.exit_code is None


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a",
        "http://",
    ],
)
def test_web_fetch_rejects_non_http_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        _validate_url(bad_url)


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("192.168.1.10", False),
        ("169.254.169.254", False),
        ("::1", False),
        ("93.184.216.34", True),
    ],
)
def test_web_fetch_public_address_classification(ip: str, expected: bool) -> None:
    assert _is_public_address(ip) is expected


async def test_web_fetch_blocks_dns_resolving_to_private_host() -> None:
    async def private_resolver(_host: str, _port: int) -> list[str]:
        return ["127.0.0.1"]

    parts = _validate_url("https://public.example/page")
    with pytest.raises(ValueError):
        await _assert_public_host(parts, private_resolver)


async def test_web_fetch_revalidates_redirects_and_refuses_downgrade() -> None:
    async def resolver(host: str, _port: int) -> list[str]:
        if host == "internal.example":
            return ["10.0.0.9"]
        return ["93.184.216.34"]

    def handler_private(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://internal.example/secret"})

    with pytest.raises(ValueError, match="private/reserved"):
        await fetch_page(
            "https://public.example/start",
            transport=httpx.MockTransport(handler_private),
            resolver=resolver,
        )

    def handler_downgrade(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://public.example/insecure"})

    with pytest.raises(ValueError, match="downgrade"):
        await fetch_page(
            "https://public.example/start",
            transport=httpx.MockTransport(handler_downgrade),
            resolver=resolver,
        )

    def handler_loop(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://public.example/loop"})

    with pytest.raises(RuntimeError, match=f"more than {MAX_REDIRECTS}"):
        await fetch_page(
            "https://public.example/start",
            transport=httpx.MockTransport(handler_loop),
            resolver=resolver,
        )


async def test_web_fetch_renders_html_off_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading
    import time

    from on_core._internal.actions.tools.controlled._web import fetch as fetch_mod

    loop_thread = threading.get_ident()
    render_threads: list[int] = []
    closed_before_render: list[bool] = []
    closed_flags: dict[str, bool] = {}

    class TrackedStream(httpx.AsyncByteStream):
        def __init__(self, key: str, body: bytes) -> None:
            self._key = key
            self._body = body

        async def __aiter__(self):
            yield self._body

        async def aclose(self) -> None:
            closed_flags[self._key] = True

    def fake_extract(html: str, url: str) -> str:
        render_threads.append(threading.get_ident())
        closed_before_render.append(closed_flags.get(url, False))
        time.sleep(0.15)
        return f"md:{url}:{len(html)}"

    monkeypatch.setattr(fetch_mod, "html_to_markdown", fake_extract)

    async def resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        closed_flags[key] = False
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            stream=TrackedStream(key, b"<html><body><p>hello</p></body></html>"),
        )

    transport = httpx.MockTransport(handler)
    ticks = 0
    done = False

    async def ticker() -> None:
        nonlocal ticks
        while not done:
            await asyncio.sleep(0.01)
            ticks += 1

    tick_task = asyncio.create_task(ticker())
    try:
        r1, r2 = await asyncio.gather(
            fetch_page("https://public.example/a", transport=transport, resolver=resolver),
            fetch_page("https://public.example/b", transport=transport, resolver=resolver),
        )
    finally:
        done = True
        await tick_task

    assert r1.text.startswith("md:https://public.example/a:")
    assert r2.text.startswith("md:https://public.example/b:")
    assert len(render_threads) == 2
    assert all(tid != loop_thread for tid in render_threads)
    assert closed_before_render == [True, True]
    assert ticks >= 5


def test_edit_file_rejects_missing_and_ambiguous_matches(tmp_path: Path) -> None:
    target = tmp_path / "dup.txt"
    target.write_text("foo bar foo\n", encoding="utf-8")

    with pytest.raises(ValueError):
        edit_file(str(target), "missing", "baz")
    with pytest.raises(ValueError):
        edit_file(str(target), "foo", "baz")
    edit_file(str(target), "foo", "baz", replaceAll=True)
    assert target.read_text(encoding="utf-8") == "baz bar baz\n"


async def test_large_tool_output_spills_to_outputs_dir(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    big_file = ws / "big.txt"
    line = "x" * 100 + "\n"
    big_file.write_text(line * ((MAX_OUTPUT_CHARS // 80) + 50), encoding="utf-8")

    async with Engine() as engine:
        session = engine.create_session(ws)
        runtime = session._session_orchestrator
        out = await call_tool_function(
            runtime.tools,
            "read",
            {"path": str(big_file), "limit": 2000},
            view=runtime.tool_view(),
            call_id="big-1",
            outputs_dir=runtime.outputs_dir,
        )
        assert len(out) <= MAX_OUTPUT_CHARS + 2_000
        spilled = list(runtime.outputs_dir.glob("*")) if runtime.outputs_dir.exists() else []
        assert spilled or "truncated" in out.lower()
        await session.close()


def test_all_tool_functions_are_coroutines() -> None:
    import inspect

    from on_core._internal.actions.tools import PRIMARY_TOOLS, SUBAGENT_TOOLS

    for tool in (*PRIMARY_TOOLS, *SUBAGENT_TOOLS):
        assert tool.func is not None, tool.name
        assert inspect.iscoroutinefunction(tool.func), tool.name
