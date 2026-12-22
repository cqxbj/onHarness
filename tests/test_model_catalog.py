"""Offline tests for on_core provider model catalog discovery and caching."""

from __future__ import annotations

import httpx2
import pytest

from on_core._internal.model.llm import (
    ConnectionUsageInternal,
    ModelOptionInternal,
    QuotaWindowInternal,
    clear_connection_usage_cache,
    clear_model_catalog_cache,
    fetch_connection_usage,
    list_connection_models,
    opencode_usage_url,
    parse_openai_models,
    parse_opencode_models,
    parse_opencode_usage,
)
from on_core._internal.state.config import ConnectionInternal
from on_desktop.formatting import format_context_window


def _opencode_payload() -> dict[str, object]:
    return {
        "object": "list",
        "data": [
            {
                "id": "glm-5.3",
                "name": "GLM-5.3",
                "type": "chat",
                "api": {"chat-completions": {}},
                "capabilities": {"tools": {"supported": True}},
                "limit": {"context": 1_000_000},
                "go": {"featured": True},
            },
            {
                "id": "deepseek-v4.1-flash",
                "name": "DeepSeek V4.1 Flash",
                "type": "chat",
                "api": {"chat-completions": {}},
                "capabilities": {"tools": {"supported": True}},
                "limit": {"context": 1_000_000},
                "go": {"featured": True},
            },
            {
                "id": "minimax-m4",
                "name": "MiniMax M4",
                "type": "chat",
                "api": {"chat-completions": {}, "messages": {}},
                "capabilities": {"tools": {"supported": True}},
                "limit": {"context": 1_000_000},
                "go": {"featured": False},
            },
            {
                "id": "minimax-m4",
                "name": "MiniMax M4 Duplicate",
                "type": "chat",
                "api": {"chat-completions": {}},
                "capabilities": {"tools": {"supported": True}},
            },
            {
                "id": "no-tools",
                "name": "No Tools",
                "type": "chat",
                "api": {"chat-completions": {}},
                "capabilities": {"tools": {"supported": False}},
            },
            {
                "id": "gpt-6-luna",
                "name": "GPT-6 Luna",
                "type": "chat",
                "api": {"responses": {}},
                "capabilities": {"tools": {"supported": True}},
            },
            {
                "id": "jev-1.16",
                "name": "Jev 1.16",
                "type": "decision",
                "api": {"systemone": {}},
                "capabilities": {"tools": {"supported": False}},
            },
            "not-a-dict",
        ],
    }


def test_parse_opencode_and_openai_models() -> None:
    assert parse_opencode_models(_opencode_payload()) == (
        ModelOptionInternal("deepseek-v4.1-flash", "DeepSeek V4.1 Flash", 1_000_000, True),
        ModelOptionInternal("glm-5.3", "GLM-5.3", 1_000_000, True),
        ModelOptionInternal("gpt-6-luna", "GPT-6 Luna", None, False),
        ModelOptionInternal("minimax-m4", "MiniMax M4", 1_000_000, False),
    )
    assert parse_opencode_models({}) == ()
    assert parse_opencode_models({"data": "invalid"}) == ()

    openai_payload = {
        "object": "list",
        "data": [
            {"id": "gpt-5"},
            {"id": "text-embedding-3-small"},
            {"id": "whisper-1"},
            {"id": "gpt-4.1", "name": "GPT-4.1", "context_window": 1_048_576},
            {"id": "gpt-4.1"},
            {"id": "  "},
        ],
    }
    assert parse_openai_models(openai_payload, filter_non_chat=True) == (
        ModelOptionInternal("gpt-4.1", "GPT-4.1", 1_048_576),
        ModelOptionInternal("gpt-5", "gpt-5"),
    )


def test_format_context_window() -> None:
    assert format_context_window(None) == ""
    assert format_context_window(0) == ""
    assert format_context_window(32_768) == "33K"
    assert format_context_window(500_000) == "500K"
    assert format_context_window(1_000_000) == "1M"
    assert format_context_window(1_048_576) == "1M"
    assert format_context_window(1_500_000) == "1.5M"


async def test_list_connection_models_opencode_openai_and_deepseek_caching() -> None:
    clear_model_catalog_cache()
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        calls.append((url, request.headers.get("authorization")))
        if "opencode.ai" in url:
            return httpx2.Response(200, json=_opencode_payload())
        return httpx2.Response(
            200,
            json={"object": "list", "data": [{"id": "deepseek-chat"}, {"id": "whisper-1"}]},
        )

    transport = httpx2.MockTransport(handler)
    opencode = ConnectionInternal(
        name="oc",
        provider="opencode",
        base_url="https://opencode.ai/inference/go/openai/v1/",
        api_key="oc-key",
    )
    first = await list_connection_models(opencode, transport=transport)
    second = await list_connection_models(opencode, transport=transport)
    assert first == second and len(first) == 4
    # OpenCode Go catalog fetch sends Bearer auth when configured and caches per key.
    assert calls == [("https://opencode.ai/inference/go/openai/v1/models", "Bearer oc-key")]

    # OpenAI empty base_url resolves to https://api.openai.com/v1/models with Bearer auth.
    openai_conn = ConnectionInternal(name="oai", provider="openai", base_url="", api_key="sk-oai")
    oai_models = await list_connection_models(openai_conn, transport=transport)
    assert oai_models == (ModelOptionInternal("deepseek-chat", "deepseek-chat"),)
    assert calls[-1] == ("https://api.openai.com/v1/models", "Bearer sk-oai")

    # DeepSeek caches per hashed API key and force=True bypasses cache.
    ds_a = ConnectionInternal(
        name="ds-a", provider="deepseek", base_url="https://api.deepseek.com", api_key="sk-a"
    )
    ds_b = ConnectionInternal(
        name="ds-b", provider="deepseek", base_url="https://api.deepseek.com", api_key="sk-b"
    )
    await list_connection_models(ds_a, transport=transport)
    await list_connection_models(ds_a, transport=transport)
    await list_connection_models(ds_b, transport=transport)
    await list_connection_models(ds_a, force=True, transport=transport)
    assert calls[2:] == [
        ("https://api.deepseek.com/models", "Bearer sk-a"),
        ("https://api.deepseek.com/models", "Bearer sk-b"),
        ("https://api.deepseek.com/models", "Bearer sk-a"),
    ]

    # Custom endpoint with missing base_url fails loudly.
    bad_custom = ConnectionInternal(name="bad", provider="custom", base_url="", api_key="k")
    with pytest.raises(ValueError, match="no base_url"):
        await list_connection_models(bad_custom, transport=transport)

    clear_model_catalog_cache()
    with pytest.raises(httpx2.HTTPStatusError):
        await list_connection_models(
            opencode,
            transport=httpx2.MockTransport(lambda _r: httpx2.Response(503)),
        )


def test_opencode_usage_url_and_parser() -> None:
    assert (
        opencode_usage_url("https://opencode.ai/inference/go/openai/v1")
        == "https://opencode.ai/inference/go/v1/usage"
    )
    assert (
        opencode_usage_url("https://opencode.ai/inference/go/anthropic/v1/")
        == "https://opencode.ai/inference/go/v1/usage"
    )
    assert (
        opencode_usage_url("https://opencode.ai/zen/go")
        == "https://opencode.ai/zen/go/v1/usage"
    )
    assert (
        opencode_usage_url("https://opencode.ai/zen/go/v1")
        == "https://opencode.ai/zen/go/v1/usage"
    )
    assert opencode_usage_url("") is None
    assert opencode_usage_url("not-a-url") is None

    payload = {
        "usage": {
            "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-12-20T15:59:18.000Z"},
            "weekly": {"status": "ok", "percent": 65, "resetsAt": "2026-12-21T00:00:00.000Z"},
            "monthly": {"status": "ok", "percent": 78, "resetsAt": "2026-12-30T06:58:36.000Z"},
        }
    }
    assert parse_opencode_usage(payload) == ConnectionUsageInternal(
        windows=(
            QuotaWindowInternal("5h", 0.0, "ok", "2026-12-20T15:59:18.000Z"),
            QuotaWindowInternal("wk", 65.0, "ok", "2026-12-21T00:00:00.000Z"),
            QuotaWindowInternal("mo", 78.0, "ok", "2026-12-30T06:58:36.000Z"),
        )
    )
    assert parse_opencode_usage({}) is None
    assert parse_opencode_usage({"usage": {"rolling": {"percent": True}}}) is None


async def test_fetch_connection_usage_opencode_caching_and_errors() -> None:
    clear_connection_usage_cache()
    calls: list[tuple[str, str | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append((str(request.url), request.headers.get("authorization")))
        return httpx2.Response(
            200,
            json={
                "usage": {
                    "rolling": {"status": "ok", "percent": 12, "resetsAt": ""},
                    "weekly": {"status": "ok", "percent": 40, "resetsAt": ""},
                    "monthly": {"status": "ok", "percent": 82, "resetsAt": ""},
                }
            },
        )

    transport = httpx2.MockTransport(handler)
    ds = ConnectionInternal(
        name="ds", provider="deepseek", base_url="https://api.deepseek.com", api_key="sk"
    )
    assert await fetch_connection_usage(ds, transport=transport) is None
    assert calls == []

    oc = ConnectionInternal(
        name="oc",
        provider="opencode",
        base_url="https://opencode.ai/inference/go/openai/v1",
        api_key="oc-key",
    )
    first = await fetch_connection_usage(oc, transport=transport)
    second = await fetch_connection_usage(oc, transport=transport)
    assert first == second
    assert first is not None and len(first.windows) == 3
    assert calls == [("https://opencode.ai/inference/go/v1/usage", "Bearer oc-key")]

    await fetch_connection_usage(oc, force=True, transport=transport)
    assert len(calls) == 2

    oc_no_key = ConnectionInternal(
        name="oc-empty",
        provider="opencode",
        base_url="https://opencode.ai/inference/go/openai/v1",
        api_key="",
    )
    with pytest.raises(ValueError, match="No API key"):
        await fetch_connection_usage(oc_no_key, transport=transport)

    clear_connection_usage_cache()
    with pytest.raises(httpx2.HTTPStatusError):
        await fetch_connection_usage(
            oc,
            transport=httpx2.MockTransport(lambda _r: httpx2.Response(403)),
        )
