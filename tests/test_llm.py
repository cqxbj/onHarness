"""Tests for LLM stream assembly, transient retry policy, and retired client draining."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError

from on_core._internal.model import llm as _llm


def _chunk(
    *,
    content: str | None = None,
    reasoning_content: str | None = None,
    tool_calls: list[object] | None = None,
    finish_reason: str | None = None,
    usage: object | None = None,
    no_choices: bool = False,
) -> SimpleNamespace:
    if no_choices:
        return SimpleNamespace(choices=[], usage=usage)
    delta = SimpleNamespace(
        content=content,
        reasoning_content=reasoning_content,
        reasoning=None,
        tool_calls=tool_calls,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=usage)


def _tool_delta(index: int, *, id: str | None = None, name: str | None = None, args: str = ""):
    fn = SimpleNamespace(name=name, arguments=args)
    return SimpleNamespace(index=index, id=id, function=fn)


async def _aiter(items):
    for item in items:
        yield item


async def test_consume_stream_assembles_fragments_reasoning_tools_and_usage() -> None:
    chunks = [
        _chunk(reasoning_content="think "),
        _chunk(reasoning_content="more"),
        _chunk(content="Hello "),
        _chunk(content="world"),
        _chunk(tool_calls=[_tool_delta(0, id="c1", name="read", args='{"pa')]),
        # Duplicate id/name from tolerant providers must not overwrite or duplicate.
        _chunk(tool_calls=[_tool_delta(0, id="c1", name="read", args='th": "a.txt"}')]),
        _chunk(finish_reason="tool_calls"),
        _chunk(
            no_choices=True,
            usage=SimpleNamespace(
                prompt_tokens=120,
                completion_tokens=30,
                prompt_tokens_details=SimpleNamespace(cached_tokens=80),
            ),
        ),
    ]

    text_seen: list[str] = []
    think_seen: list[str] = []
    stream_seen: list[tuple[str, str]] = []
    output_signals = 0

    def on_output() -> None:
        nonlocal output_signals
        output_signals += 1

    msg, usage, finish_reason = await _llm._consume_stream(
        _aiter(chunks),
        on_content=text_seen.append,
        on_thinking=think_seen.append,
        on_tool_stream=lambda n, a: stream_seen.append((n, a)),
        on_output=on_output,
    )

    assert "".join(text_seen) == "Hello world"
    assert "".join(think_seen) == "think more"
    assert msg["content"] == "Hello world"
    assert msg["reasoning_content"] == "think more"
    assert "finish_reason" not in msg  # must never be replayed on assistant messages
    assert finish_reason == "tool_calls"
    assert msg["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read", "arguments": '{"path": "a.txt"}'},
        }
    ]
    assert usage == {"prompt_tokens": 120, "completion_tokens": 30, "cached_tokens": 80}
    assert output_signals >= 1
    assert stream_seen


def _status_error(status: int, headers: dict[str, str] | None = None) -> APIStatusError:
    req = httpx.Request("POST", "https://example.com/v1/chat/completions")
    resp = httpx.Response(status, headers=headers or {}, request=req)
    return APIStatusError(f"HTTP {status}", response=resp, body=None)


def test_transient_retry_classification_and_retry_after_headers() -> None:
    req = httpx.Request("POST", "https://example.com/v1/chat/completions")

    r429_ms = _llm._transient_retry(_status_error(429, {"retry-after-ms": "250"}), 1)
    assert r429_ms is not None
    assert r429_ms[0] == "Rate limited"
    assert r429_ms[1] == pytest.approx(0.25)

    r429_s = _llm._transient_retry(_status_error(429, {"retry-after": "2"}), 1)
    assert r429_s is not None and r429_s[1] == pytest.approx(2.0)

    assert _llm._transient_retry(_status_error(408), 1) is not None
    assert _llm._transient_retry(_status_error(503), 1) is not None
    assert _llm._transient_retry(APITimeoutError(request=req), 1) is not None
    assert _llm._transient_retry(APIConnectionError(request=req), 1) is not None

    # Non-transient client errors must NOT retry.
    assert _llm._transient_retry(_status_error(400), 1) is None
    assert _llm._transient_retry(_status_error(401), 1) is None
    assert _llm._transient_retry(_status_error(404), 1) is None
    assert _llm._transient_retry(ValueError("bad"), 1) is None


async def test_drain_retired_clients_closes_all_and_ignores_close_errors() -> None:
    closed: list[str] = []

    class GoodClient:
        async def close(self) -> None:
            closed.append("good")

    class BadClient:
        async def close(self) -> None:
            closed.append("bad")
            raise RuntimeError("close failure")

    _llm._retire_sdk_client(GoodClient())
    _llm._retire_sdk_client(BadClient())
    await _llm.drain_retired_clients()
    assert set(closed) == {"good", "bad"}
