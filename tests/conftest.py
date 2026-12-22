"""Shared fixtures and deterministic fakes for the CI-ready test suite."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import on_core._internal.primitives.persistence as persistence_module


@pytest.fixture(autouse=True)
def _isolated_user_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep all user-level config, skills, MCP, permissions, and sessions isolated."""
    monkeypatch.setattr(persistence_module, "_is_packaged", lambda: True)
    user_root = tmp_path.parent / f"{tmp_path.name}-user-home"
    user_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(user_root))
    monkeypatch.setenv("APPDATA", str(user_root))
    return user_root


@pytest.fixture(autouse=True)
def _disable_login_shell_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from executing the developer's login-shell rc files."""
    monkeypatch.setenv("ON_HARNESS_SHELL_ENV", "off")


class FakeLLM:
    """Deterministic async LLM stub returning queued replies in order."""

    def __init__(
        self,
        replies: list[tuple[dict[str, Any], dict[str, int] | None, str | None]] | None = None,
        *,
        on_call: Callable[[list[dict[str, Any]]], Any] | None = None,
    ) -> None:
        self.replies = list(replies or [])
        self.on_call = on_call
        self.requests: list[list[dict[str, Any]]] = []
        self.name = "fake"
        self.model = "fake-model"
        self.configured = True
        self.connection = None
        self.closed = False

    def rebind(self, connection: Any) -> None:
        self.connection = connection
        self.name = connection.name if connection is not None else ""
        self.model = connection.model if connection is not None else ""
        self.configured = bool(connection is not None and connection.model and connection.api_key)

    async def close(self) -> None:
        self.closed = True

    async def chat(
        self,
        reasoning_effort: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_content: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        on_note: Callable[[str], None] | None = None,
        on_tool_stream: Callable[[str, str], None] | None = None,
    ) -> tuple[dict[str, Any], dict[str, int] | None, str | None]:
        snapshot = [dict(m) for m in messages]
        self.requests.append(snapshot)
        if self.on_call is not None:
            result = self.on_call(snapshot)
            if asyncio.iscoroutine(result):
                await result
        if not self.replies:
            msg: dict[str, Any] = {"role": "assistant", "content": "done"}
            if on_content is not None:
                on_content("done")
            return msg, {"prompt_tokens": 10, "completion_tokens": 2}, "stop"
        msg, usage, finish_reason = self.replies.pop(0)
        if on_thinking is not None and msg.get("reasoning_content"):
            on_thinking(str(msg["reasoning_content"]))
        if on_tool_stream is not None and msg.get("tool_calls"):
            for call in msg["tool_calls"]:
                fn = call.get("function", {})
                on_tool_stream(str(fn.get("name", "")), str(fn.get("arguments", "")))
        if on_content is not None and msg.get("content"):
            on_content(str(msg["content"]))
        return dict(msg), usage, finish_reason
