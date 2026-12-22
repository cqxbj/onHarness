"""Model client and named connections."""

from __future__ import annotations

import asyncio
import hashlib
import math
import random
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai.types.chat import ChatCompletionChunk

from ...version import DISPLAY_VERSION
from ..state.config import PROVIDER_CHOICES, ConnectionInternal, infer_provider_id
from ..state.types import AssistantMessage, ChatMessage

# The host may pass a versioned label such as "on-harness/preview-0.1.0".
DEFAULT_USER_AGENT = "on-harness"

# Segmented HTTP timeouts so wedged streams fail cleanly instead of hanging
# until the SDK's 10-minute default. read applies per chunk during streaming.
LLM_CONNECT_TIMEOUT_S = 15.0
LLM_READ_TIMEOUT_S = 120.0
LLM_WRITE_TIMEOUT_S = 30.0
LLM_POOL_TIMEOUT_S = 15.0


_DEFAULT_TIMEOUT = httpx2.Timeout(
    connect=LLM_CONNECT_TIMEOUT_S,
    read=LLM_READ_TIMEOUT_S,
    write=LLM_WRITE_TIMEOUT_S,
    pool=LLM_POOL_TIMEOUT_S,
)

# While a model streams a tool call's JSON arguments (a large write can take
# many seconds), report accumulated progress at most this often.
_TOOL_STREAM_INTERVAL_S = 0.15

# Transient transport / rate-limit retry policy (only before any output token).
LLM_MAX_RETRIES = 3
LLM_RETRY_BASE_DELAY_S = 1.0
LLM_RETRY_MAX_DELAY_S = 30.0

# Strong refs to fire-and-forget close tasks; asyncio only keeps weak refs.
_RETIRED_CLIENT_TASKS: set[asyncio.Task[None]] = set()


# Error-text markers indicating a server rejected an optional request parameter.
_UNSUPPORTED_PARAM_MARKERS = (
    "unknown",
    "unsupported",
    "unrecognized",
    "not supported",
    "not allowed",
    "not permitted",
    "extra inputs",
    "extra_forbidden",
    "unexpected",
    "invalid",
    "does not support",
    "disallowed",
)


def _token_count(value: object) -> int:
    """Coerce a provider-reported token count; unknown shapes count as zero."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            # OverflowError covers non-finite floats such as inf.
            return 0
    return 0


def _transient_retry(exc: Exception, attempt: int) -> tuple[str, float] | None:
    """Return ``(reason, delay_s)`` for retryable transport/rate-limit errors."""
    reason: str | None = None
    # Timeouts must be checked before broader connection/transport base classes.
    if isinstance(exc, APIStatusError):
        status = exc.status_code
        if status == 429:
            reason = "Rate limited"
        elif status == 408:
            reason = "Request timed out"
        elif 500 <= status < 600:
            reason = f"Server error ({status})"
    elif isinstance(exc, (APITimeoutError, httpx2.TimeoutException)):
        reason = "Request timed out"
    elif isinstance(exc, (APIConnectionError, httpx2.TransportError)):
        reason = "Connection error"
    if reason is None:
        return None

    # Honor numeric Retry-After headers when present; else exponential backoff ±25%.
    delay: float | None = None
    if isinstance(exc, APIStatusError):
        for header, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            raw = exc.response.headers.get(header)
            if raw is None:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value) and value >= 0:
                delay = min(value * scale, LLM_RETRY_MAX_DELAY_S)
                break
    if delay is None:
        base = LLM_RETRY_BASE_DELAY_S * (2 ** (attempt - 1))
        delay = min(LLM_RETRY_MAX_DELAY_S, base * random.uniform(0.75, 1.25))
    return reason, delay


async def _consume_stream(
    stream: AsyncIterator[ChatCompletionChunk],
    on_content: Callable[[str], None] | None = None,
    on_thinking: Callable[[str], None] | None = None,
    *,
    on_tool_stream: Callable[[str, str], None] | None = None,
    on_output: Callable[[], None] | None = None,
) -> tuple[AssistantMessage, dict[str, int] | None, str | None]:
    """Assemble a chunk stream into (message, usage, finish_reason).

    Rules:
    - accumulate delta.content fragments;
    - delta.reasoning_content (or reasoning) is forwarded to on_thinking for
      display and also kept as the assistant message's reasoning_content, so
      DeepSeek can receive it back when tools are present;
    - group tool_calls by index; arguments is a fragmented string that must be
      appended, never overwritten;
    - id / name normally appear once, so write them only when empty; this also
      tolerates servers that repeat them in every fragment;
    - finish_reason appears on the last chunk that carries a choice (None on
      every earlier chunk); the last non-None value wins. It is returned
      separately, never stored on the message: assistant messages are replayed
      to the provider, and an extra key would be rejected;
    - final chunks without choices carry no content but may carry usage
      (include_usage mode);
    - on_output is called as soon as any content, reasoning, or tool-call
      fragment arrives so the caller knows retrying is no longer safe;
    - on_tool_stream(name, arguments_so_far) is a throttled progress signal
      while a tool call's arguments are still being generated.
    """
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    slots: dict[int, dict[str, str]] = {}
    usage: dict[str, int] | None = None
    finish_reason: str | None = None
    stream_emitted_at: dict[int, float] = {}

    async for chunk in stream:
        raw_usage: object = getattr(chunk, "usage", None)
        if raw_usage is not None:
            usage = {
                "prompt_tokens": _token_count(getattr(raw_usage, "prompt_tokens", 0)),
                "completion_tokens": _token_count(getattr(raw_usage, "completion_tokens", 0)),
            }
            # Prompt-cache statistics are provider extensions. OpenAI-compatible
            # endpoints report them under prompt_tokens_details.cached_tokens;
            # DeepSeek reports prompt_cache_hit_tokens at the top level. Keep
            # the key absent when neither is present, so downstream code can
            # tell "not reported" from "zero tokens cached".
            details: object = getattr(raw_usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None)
            if cached is None:
                cached = getattr(raw_usage, "prompt_cache_hit_tokens", None)
            if cached is not None:
                usage["cached_tokens"] = _token_count(cached)
        if not chunk.choices:  # usage-only chunk: nothing to assemble
            continue
        if chunk.choices[0].finish_reason:
            finish_reason = chunk.choices[0].finish_reason
        delta = chunk.choices[0].delta

        # Reasoning stream (DeepSeek: reasoning_content; some endpoints: reasoning):
        # show it and keep it for the next request. Both keys are extensions
        # outside the OpenAI chunk type, so they are narrowed at this boundary.
        reasoning: object = getattr(delta, "reasoning_content", None)
        if not isinstance(reasoning, str) or not reasoning:
            reasoning = getattr(delta, "reasoning", None)
        if isinstance(reasoning, str) and reasoning:
            if on_output is not None:
                on_output()
            reasoning_parts.append(reasoning)
            if on_thinking is not None:
                on_thinking(reasoning)

        if delta.content:
            if on_output is not None:
                on_output()
            # Accumulate for history and forward to the UI in real time.
            content_parts.append(delta.content)
            if on_content is not None:
                on_content(delta.content)

        for tc in delta.tool_calls or []:
            if on_output is not None:
                on_output()
            # One tool call arrives as multiple fragments; index identifies the slot:
            # setdefault creates it once, and later fragments land in the same slot.
            slot = slots.setdefault(tc.index, {"id": "", "name": "", "parts": []})
            # Keep the first id/name; arguments is the opposite: append every fragment.
            if tc.id and not slot["id"]:
                slot["id"] = tc.id
            if tc.function is not None:
                if tc.function.name and not slot["name"]:
                    slot["name"] = tc.function.name
                if tc.function.arguments:
                    # Keep fragments in a list: repeated `+=` on one huge string
                    # (a large write call) copies the whole prefix on every chunk
                    # and stalls the shared asyncio event loop.
                    parts = slot["parts"]
                    parts.append(tc.function.arguments)
                    if on_tool_stream is not None and slot["name"]:
                        now = time.monotonic()
                        last = stream_emitted_at.get(tc.index)
                        if last is None or now - last >= _TOOL_STREAM_INTERVAL_S:
                            stream_emitted_at[tc.index] = now
                            on_tool_stream(slot["name"], "".join(parts))

    message: AssistantMessage = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    if slots:
        # Sort by index to preserve the order the model emitted the calls.
        message["tool_calls"] = [
            {
                "id": slot["id"],
                "type": "function",
                "function": {"name": slot["name"], "arguments": "".join(slot["parts"])},
            }
            for _, slot in sorted(slots.items())
        ]
        # OpenAI protocol: assistant messages with tool_calls use null content.
        message["content"] = message["content"] or None
    return message, usage, finish_reason


@dataclass(frozen=True, slots=True)
class _ProviderTransport:
    """Transport quirks for one OpenAI-compatible provider."""

    send_effort_none: bool = True
    build_headers: Callable[[], dict[str, str]] | None = None
    build_extra_body: Callable[[str], dict[str, object]] | None = None


_DEFAULT_TRANSPORT = _ProviderTransport(send_effort_none=False)
_PROVIDER_TRANSPORTS: dict[str, _ProviderTransport] = {
    "opencode": _ProviderTransport(
        build_headers=lambda: {
            "x-opencode-session": uuid.uuid4().hex,
        },
    ),
    "deepseek": _ProviderTransport(
        build_extra_body=lambda effort: {
            "thinking": {"type": "disabled" if effort == "none" else "enabled"}
        },
    ),
    "openai": _ProviderTransport(),
    "custom": _DEFAULT_TRANSPORT,
}


def _endpoint_key(
    connection: ConnectionInternal | None,
) -> tuple[str, str, str] | None:
    """The parts that define a provider endpoint; a keyless connection has none."""
    if connection is None or not connection.api_key:
        return None
    return (connection.api_key, connection.base_url, connection.provider)


def _retire_sdk_client(client: object | None) -> None:
    """Schedule best-effort cleanup for a replaced provider client (sync code)."""
    if client is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No loop (sync host/tests): the client is collected with its owner.
        return

    async def _close() -> None:
        try:
            await client.close()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - best-effort retirement cleanup
            pass

    task = loop.create_task(_close())
    _RETIRED_CLIENT_TASKS.add(task)
    task.add_done_callback(_RETIRED_CLIENT_TASKS.discard)


async def drain_retired_clients() -> None:
    """Await any pending background client-close tasks before shutdown."""
    while _RETIRED_CLIENT_TASKS:
        pending = tuple(_RETIRED_CLIENT_TASKS)
        _RETIRED_CLIENT_TASKS.difference_update(pending)
        await asyncio.gather(*pending, return_exceptions=True)


_OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
# Session-scoped cache: fetched once per app launch (or per key/URL change),
# refreshed on demand via force=True (the picker's refresh button).
_MODEL_CATALOG_CACHE: dict[tuple[str, str, str], tuple[ModelOptionInternal, ...]] = {}
_USAGE_CACHE_TTL_S = 120.0
_USAGE_CACHE: dict[tuple[str, str, str], tuple[float, ConnectionUsageInternal]] = {}
_OPENCODE_USAGE_WINDOWS = (
    ("rolling", "5h"),
    ("weekly", "wk"),
    ("monthly", "mo"),
)
_OPENAI_NON_CHAT_PREFIXES = (
    "text-embedding-",
    "whisper-",
    "tts-",
    "dall-e-",
    "omni-moderation-",
    "moderation-",
    "gpt-image-",
    "sora-",
)


@dataclass(frozen=True, slots=True)
class ModelOptionInternal:
    """One model discovered from a provider's ``/models`` endpoint."""

    id: str
    name: str
    context: int | None = None
    featured: bool = False


@dataclass(frozen=True, slots=True)
class QuotaWindowInternal:
    """One rolling quota bucket reported by a provider (e.g. 5h, wk, mo)."""

    label: str
    percent: float
    status: str = "ok"
    resets_at: str = ""


@dataclass(frozen=True, slots=True)
class ConnectionUsageInternal:
    """Provider quota/usage snapshot for one saved connection."""

    windows: tuple[QuotaWindowInternal, ...] = ()


def parse_opencode_models(payload: object) -> tuple[ModelOptionInternal, ...]:
    """Filter an OpenCode Go ``/models`` response to tool-capable chat models."""
    if not isinstance(payload, Mapping):
        return ()
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return ()

    seen: set[str] = set()
    options: list[ModelOptionInternal] = []
    for entry in raw_items:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("type") != "chat":
            continue
        capabilities = entry.get("capabilities")
        tools = capabilities.get("tools") if isinstance(capabilities, Mapping) else None
        if not isinstance(tools, Mapping) or not tools.get("supported"):
            continue
        raw_id = entry.get("id")
        if not isinstance(raw_id, str):
            continue
        model_id = raw_id.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)

        raw_name = entry.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else model_id

        go_meta = entry.get("go")
        featured = bool(go_meta.get("featured")) if isinstance(go_meta, Mapping) else False
        options.append(
            ModelOptionInternal(
                id=model_id,
                name=name,
                context=_extract_context_window(entry),
                featured=featured,
            )
        )

    options.sort(key=lambda item: (not item.featured, item.name.casefold(), item.id.casefold()))
    return tuple(options)


def _extract_context_window(entry: Mapping[str, object]) -> int | None:
    """Extract a model's reported context window from common ``/models`` schemas."""
    candidates: list[object] = [
        entry.get("context_window"),
        entry.get("context_length"),
        entry.get("max_model_len"),
    ]
    limit = entry.get("limit")
    if isinstance(limit, Mapping):
        candidates.append(limit.get("context"))
    for raw in candidates:
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
            return raw
    return None


def parse_openai_models(
    payload: object,
    *,
    filter_non_chat: bool = False,
) -> tuple[ModelOptionInternal, ...]:
    """Parse a standard OpenAI-compatible ``/models`` response.

    Reads optional ``name`` and context-window metadata (e.g. DeepSeek's
    ``context_window``, OpenRouter's ``context_length``, vLLM's ``max_model_len``)
    when present.
    """
    if not isinstance(payload, Mapping):
        return ()
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return ()

    seen: set[str] = set()
    options: list[ModelOptionInternal] = []
    for entry in raw_items:
        if not isinstance(entry, Mapping):
            continue
        raw_id = entry.get("id")
        if not isinstance(raw_id, str):
            continue
        model_id = raw_id.strip()
        if not model_id or model_id in seen:
            continue
        if filter_non_chat and model_id.casefold().startswith(_OPENAI_NON_CHAT_PREFIXES):
            continue
        seen.add(model_id)
        raw_name = entry.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else model_id
        options.append(
            ModelOptionInternal(
                id=model_id,
                name=name,
                context=_extract_context_window(entry),
            )
        )

    options.sort(key=lambda item: item.id.casefold())
    return tuple(options)


def clear_model_catalog_cache() -> None:
    """Clear the in-memory provider model catalog cache."""
    _MODEL_CATALOG_CACHE.clear()


def clear_connection_usage_cache() -> None:
    """Clear the in-memory provider quota/usage cache."""
    _USAGE_CACHE.clear()


def opencode_usage_url(base_url: str) -> str | None:
    """Derive OpenCode Go's ``/v1/usage`` URL from a connection's inference ``base_url``.

    OpenCode serves Go quota at ``/inference/go/v1/usage`` (or ``/zen/go/v1/usage``),
    NOT under the ``/openai/v1`` inference prefix.
    """
    raw = base_url.strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return None
    path = parts.path.rstrip("/")
    for marker in ("/inference/go", "/zen/go"):
        idx = path.find(marker)
        if idx != -1:
            usage_path = f"{path[: idx + len(marker)]}/v1/usage"
            return urlunsplit((parts.scheme, parts.netloc, usage_path, "", ""))
    if path.endswith("/v1/usage"):
        usage_path = path
    else:
        for suffix in ("/openai/v1", "/anthropic/v1", "/google/v1beta", "/v1"):
            if path.endswith(suffix):
                path = path[: -len(suffix)]
                break
        usage_path = f"{path}/v1/usage"
    return urlunsplit((parts.scheme, parts.netloc, usage_path, "", ""))


def parse_opencode_usage(payload: object) -> ConnectionUsageInternal | None:
    """Parse an OpenCode Go ``/v1/usage`` payload into rolling quota windows."""
    if not isinstance(payload, Mapping):
        return None
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, Mapping):
        return None

    windows: list[QuotaWindowInternal] = []
    for key, label in _OPENCODE_USAGE_WINDOWS:
        entry = raw_usage.get(key)
        if not isinstance(entry, Mapping):
            continue
        raw_pct = entry.get("percent")
        if not isinstance(raw_pct, (int, float)) or isinstance(raw_pct, bool):
            continue
        pct = float(raw_pct)
        if not math.isfinite(pct):
            continue
        raw_status = entry.get("status")
        status = raw_status.strip() if isinstance(raw_status, str) and raw_status.strip() else "ok"
        raw_reset = entry.get("resetsAt")
        resets_at = raw_reset.strip() if isinstance(raw_reset, str) else ""
        windows.append(
            QuotaWindowInternal(
                label=label,
                percent=max(0.0, pct),
                status=status,
                resets_at=resets_at,
            )
        )
    if not windows:
        return None
    return ConnectionUsageInternal(windows=tuple(windows))


async def fetch_connection_usage(
    connection: ConnectionInternal,
    *,
    force: bool = False,
    timeout_s: float = 6.0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> ConnectionUsageInternal | None:
    """Fetch rolling quota usage for one connection when the provider supports it."""
    provider_id = (
        connection.provider
        if connection.provider in PROVIDER_CHOICES
        else infer_provider_id(connection.base_url)
    )
    if provider_id != "opencode":
        return None

    api_key = connection.api_key.strip()
    if not api_key:
        raise ValueError("No API key")
    url = opencode_usage_url(connection.base_url)
    if url is None:
        raise ValueError("No base URL")

    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    cache_key = (provider_id, url, key_hash)
    now = time.monotonic()
    if not force:
        cached = _USAGE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _USAGE_CACHE_TTL_S:
            return cached[1]

    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx2.AsyncClient(timeout=timeout_s, transport=transport) as client:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        payload: object = response.json()

    usage = parse_opencode_usage(payload)
    if usage is None:
        return None
    _USAGE_CACHE[cache_key] = (now, usage)
    return usage


async def list_connection_models(
    connection: ConnectionInternal,
    *,
    force: bool = False,
    timeout_s: float = 8.0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> tuple[ModelOptionInternal, ...]:
    """Fetch available models for one connection using its stored endpoint and key."""
    provider_id = (
        connection.provider
        if connection.provider in PROVIDER_CHOICES
        else infer_provider_id(connection.base_url)
    )
    endpoint_base = connection.base_url.strip().rstrip("/")
    if not endpoint_base and provider_id == "openai":
        endpoint_base = _OPENAI_DEFAULT_BASE_URL
    if not endpoint_base:
        raise ValueError(f"connection '{connection.name}' has no base_url")

    api_key = connection.api_key.strip()
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16] if api_key else ""
    cache_key = (provider_id, endpoint_base, key_hash)
    if not force:
        cached = _MODEL_CATALOG_CACHE.get(cache_key)
        if cached is not None:
            return cached

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    url = f"{endpoint_base}/models"
    async with httpx2.AsyncClient(timeout=timeout_s, transport=transport) as client:
        response = await client.get(url, headers=headers or None)
        response.raise_for_status()
        payload: object = response.json()

    if provider_id == "opencode":
        models = parse_opencode_models(payload)
    else:
        models = parse_openai_models(payload, filter_non_chat=(provider_id == "openai"))
    _MODEL_CATALOG_CACHE[cache_key] = models
    return models


class LLMClient:
    """One active remote-model client: endpoint connection + independent model name.

    The connection owns its endpoint, credentials, and provider transport;
    ``model`` is independent so switching models on the same connection reuses
    the existing HTTP connection pool without rebuilding the SDK client.
    """

    def __init__(
        self,
        connection: ConnectionInternal | None = None,
        model: str = "",
        *,
        user_agent: str = f"{DEFAULT_USER_AGENT}/{DISPLAY_VERSION}",
    ) -> None:
        self._connection = connection
        self._model = model.strip()
        self._user_agent = user_agent
        self._transport = _DEFAULT_TRANSPORT
        # Adaptive capability cache for this connection: once an endpoint
        # rejects stream_options or reasoning_effort with 400/422, omit the
        # unsupported field on subsequent requests.
        self._supports_stream_options = True
        self._supports_reasoning_effort = True
        self._endpoint = _endpoint_key(connection)
        self._client = self._open_provider_client(connection)

    @property
    def connection(self) -> ConnectionInternal | None:
        """The endpoint connection currently bound to this client."""
        return self._connection

    @property
    def name(self) -> str:
        """The saved connection name ("" when no connection is configured)."""
        return self._connection.name if self._connection is not None else ""

    @property
    def model(self) -> str:
        """The model identifier this client sends ("" when unset)."""
        return self._model

    @property
    def configured(self) -> bool:
        """Whether this client can currently make a model request."""
        return self._client is not None and bool(self._model)

    def _open_provider_client(self, connection: ConnectionInternal | None) -> AsyncOpenAI | None:
        provider = connection.provider if connection is not None else ""
        base_url = connection.base_url if connection is not None else ""
        provider_id = provider if provider in PROVIDER_CHOICES else infer_provider_id(base_url)
        self._transport = _PROVIDER_TRANSPORTS.get(provider_id, _DEFAULT_TRANSPORT)

        headers = {"User-Agent": self._user_agent}
        if self._transport.build_headers is not None:
            headers.update(self._transport.build_headers())

        # Stay constructible before first-run setup: no key means no client.
        # Disable SDK retries (max_retries=0) so chat() owns backoff, on_note
        # notifications, cancellation, and pre-token stream retry in one place.
        if connection is None or not connection.api_key:
            return None
        return AsyncOpenAI(
            api_key=connection.api_key,
            base_url=base_url or None,
            default_headers=headers,
            timeout=_DEFAULT_TIMEOUT,
            max_retries=0,
        )

    def rebind(
        self,
        connection: ConnectionInternal | None,
        *,
        model: str | None = None,
    ) -> None:
        """Switch this client's connection and/or model.

        Only an endpoint change (key/base URL/provider) rebuilds the provider
        client and resets its capability cache; a model or name change keeps
        the existing HTTP pool.
        """
        if model is not None:
            self._model = model.strip()
        endpoint = _endpoint_key(connection)
        if endpoint == self._endpoint:
            self._connection = connection
            return
        old_client = self._client
        self._connection = connection
        self._endpoint = endpoint
        self._supports_stream_options = True
        self._supports_reasoning_effort = True
        self._client = self._open_provider_client(connection)
        _retire_sdk_client(old_client)

    async def close(self) -> None:
        """Release the provider connection; safe to call more than once."""
        client = self._client
        self._client = None
        if client is not None:
            await client.close()

    def close_soon(self) -> None:
        """Schedule cleanup for a client replaced from synchronous code."""
        client = self._client
        self._client = None
        _retire_sdk_client(client)

    def _try_downgrade_request(
        self,
        exc: Exception,
        kwargs: Mapping[str, object],
    ) -> bool:
        """Remember and disable optional fields rejected with 400/422."""
        if not (isinstance(exc, APIStatusError) and exc.status_code in (400, 422)):
            return False
        param: object = getattr(exc, "param", None)
        body: object = getattr(exc, "body", None)
        if not isinstance(param, str) and isinstance(body, Mapping):
            param = body.get("param")
            if not isinstance(param, str):
                nested = body.get("error")
                if isinstance(nested, Mapping):
                    param = nested.get("param")
        param_text = param.lower() if isinstance(param, str) else ""
        text = f"{exc.message} {body or ''}".lower()
        has_marker = any(m in text for m in _UNSUPPORTED_PARAM_MARKERS)

        downgraded = False
        if "stream_options" in kwargs and (
            param_text == "stream_options"
            or param_text.startswith("stream_options.")
            or (has_marker and ("stream_options" in text or "include_usage" in text))
        ):
            self._supports_stream_options = False
            downgraded = True
        if "reasoning_effort" in kwargs and (
            param_text == "reasoning_effort" or (has_marker and "reasoning_effort" in text)
        ):
            self._supports_reasoning_effort = False
            downgraded = True
        return downgraded

    async def chat(
        self,
        reasoning_effort: str,
        messages: list[ChatMessage],
        tools: list[dict[str, object]] | None = None,
        on_content: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        on_note: Callable[[str], None] | None = None,
        on_tool_stream: Callable[[str, str], None] | None = None,
    ) -> tuple[AssistantMessage, dict[str, int] | None, str | None]:
        """Call the bound connection's model once.

        Returns (assistant message, usage, finish_reason). usage is
        {"prompt_tokens", "completion_tokens"}, plus "cached_tokens" when the
        provider reports prompt-cache hits; None when the endpoint does not
        return usage at all. finish_reason is the provider's stop reason
        (``stop``, ``tool_calls``, ``length``, ``content_filter``; None when
        omitted). While streaming, content deltas go to on_content and
        reasoning deltas (reasoning_content, e.g. DeepSeek reasoner) go to
        on_thinking. Reasoning is also stored on the assistant message as
        reasoning_content so it can be replayed when tools are present.
        While tool-call arguments are being generated (before the tool runs),
        on_tool_stream(tool_name, arguments_so_far) reports throttled progress.

        Transient errors (429, 408, 5xx, connection/timeout failures) occurring
        before any output token is emitted are retried with bounded exponential
        backoff (honoring numeric ``Retry-After``) and reported via ``on_note``.
        When an endpoint rejects ``reasoning_effort`` or ``stream_options`` with
        400/422, this client remembers the downgrade and retries without the
        unsupported field.
        """
        client = self._client
        if client is None:
            raise RuntimeError("API key is not configured; open Settings and add an API key.")
        model = self.model

        # Once any token or tool-call delta is emitted we must not retry:
        # replaying would duplicate partial output in the UI.
        emitted_output = False

        def mark_output() -> None:
            nonlocal emitted_output
            emitted_output = True

        transient_retries = 0
        while True:
            # The SDK's create() has a large overload set of keyword-only
            # parameters, while this request is assembled incrementally
            # (effort/tools/stream_options are conditional). Keep this one
            # dynamic boundary rather than falsifying types.
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": True,
            }
            if self._supports_stream_options:
                kwargs["stream_options"] = {"include_usage": True}
            if self._transport.build_extra_body is not None:
                kwargs["extra_body"] = self._transport.build_extra_body(reasoning_effort)
            if self._supports_reasoning_effort and (
                reasoning_effort != "none" or self._transport.send_effort_none
            ):
                kwargs["reasoning_effort"] = reasoning_effort
            if tools:
                kwargs["tools"] = tools

            try:
                stream = await client.chat.completions.create(**kwargs)
                try:
                    return await _consume_stream(
                        stream,
                        on_content,
                        on_thinking,
                        on_tool_stream=on_tool_stream,
                        on_output=mark_output,
                    )
                finally:
                    # Defensive close. The SDK's AsyncStream already closes the
                    # response when iteration ends or raises, cancellation
                    # included, so this is normally a no-op; keeping it means
                    # cleanup does not depend on the provider stream's
                    # internals. A close failure must not mask the
                    # CancelledError already propagating.
                    try:
                        await stream.close()
                    except Exception:  # noqa: BLE001 - cleanup must not replace the outcome
                        pass
            except Exception as exc:
                if emitted_output:
                    raise
                if self._try_downgrade_request(exc, kwargs):
                    continue
                if transient_retries >= LLM_MAX_RETRIES:
                    raise
                retry = _transient_retry(exc, transient_retries + 1)
                if retry is None:
                    raise
                transient_retries += 1
                reason, delay = retry
                if on_note is not None:
                    delay_text = f"{delay:.1f}s" if 0 < delay < 1 else f"{round(delay)}s"
                    on_note(
                        f"{reason}, retrying in {delay_text} "
                        f"({transient_retries}/{LLM_MAX_RETRIES})…"
                    )
                await asyncio.sleep(delay)
