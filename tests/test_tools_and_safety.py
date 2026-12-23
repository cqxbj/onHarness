"""Tests for built-in tools, line endings, shell executor, and web SSRF guards."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from on_core import Engine
from on_core._internal.actions.tools._shell.executor import run_local_shell
from on_core._internal.actions.tools._web.fetch import (
    MAX_REDIRECTS,
    _assert_public_host,
    _is_public_address,
    _validate_url,
    fetch_page,
)
from on_core._internal.actions.tools.edit import edit_file
from on_core._internal.loop.tool_dispatch import call_tool_function
from on_core._internal.state.constants import MAX_OUTPUT_CHARS


async def test_file_tools_round_trip_and_preserve_crlf(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    async with Engine.ephemeral() as engine:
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

    async with Engine.ephemeral() as engine:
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
    from on_core._internal.actions.tools._host import make_host_tool

    async def handler(_args: dict[str, object]) -> str:
        return "ok"

    host_tool = make_host_tool(
        "host_probe",
        description="probe",
        parameters={"type": "object", "properties": {}},
        handler=handler,
    )
    for tool in (*PRIMARY_TOOLS, *SUBAGENT_TOOLS, host_tool):
        assert tool.func is not None, tool.name
        assert inspect.iscoroutinefunction(tool.func), tool.name
