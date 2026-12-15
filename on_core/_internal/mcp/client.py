"""MCP client connections, discovery formatting, and shared manager."""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict, replace
from pathlib import Path
from typing import IO

import httpx2

from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from ..tools._shell.environment import shell_environment
from .config import (
    McpServerConfig,
    McpServerState,
    McpServerStatus,
    McpToolInfo,
    load_mcp_config,
    save_mcp_config,
)

__all__ = ["McpManager"]

_MAX_LIST_PAGES = 20
_CLOSE_GRACE_S = 5.0
_STDERR_TAIL_CHARS = 400
_INLINE_SCHEMA_LIMIT = 10
_STATUS_TOOL_PREVIEW = 8


def _normalize_schema(raw: object) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        return {"type": "object", "properties": {}}
    schema: dict[str, object] = dict(raw)
    schema.setdefault("type", "object")
    if schema.get("type") == "object" and not isinstance(schema.get("properties"), Mapping):
        schema["properties"] = {}
    return schema


def _matches_json_type(value: object, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "null":
        return value is None
    return True


def _validate_mcp_arguments(
    schema: object, arguments: Mapping[str, object]
) -> str | None:
    """Lightweight preflight check for required keys and top-level JSON types."""
    if not isinstance(schema, Mapping):
        return None
    required = schema.get("required")
    if isinstance(required, list):
        missing = [
            key
            for key in required
            if isinstance(key, str) and key not in arguments
        ]
        if missing:
            names = ", ".join(missing)
            return f"Error: missing required MCP argument(s): {names}"
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        for key, value in arguments.items():
            prop = properties.get(key)
            if not isinstance(prop, Mapping):
                continue
            declared = prop.get("type")
            types = (
                [declared]
                if isinstance(declared, str)
                else [t for t in declared if isinstance(t, str)]
                if isinstance(declared, list)
                else []
            )
            if types and not any(_matches_json_type(value, t) for t in types):
                expected = " | ".join(types)
                return (
                    f"Error: MCP argument '{key}' expected {expected}, "
                    f"got {type(value).__name__}"
                )
    return None


def _format_call_result(result: mcp_types.Result) -> str:
    if not isinstance(result, mcp_types.CallToolResult):
        return f"Error: unexpected MCP response ({type(result).__name__})"

    parts: list[str] = []
    for block in result.content:
        if isinstance(block, mcp_types.TextContent):
            if block.text:
                parts.append(block.text)
        elif isinstance(block, mcp_types.ImageContent):
            parts.append(f"[image: {block.mime_type}]")
        elif isinstance(block, mcp_types.AudioContent):
            parts.append(f"[audio: {block.mime_type}]")
        elif isinstance(block, mcp_types.EmbeddedResource):
            resource = block.resource
            if isinstance(resource, mcp_types.TextResourceContents):
                parts.append(resource.text)
            else:
                parts.append(f"[resource: {resource.uri}]")
        elif isinstance(block, mcp_types.ResourceLink):
            parts.append(f"[resource: {block.uri}]")
        else:
            parts.append(str(block))

    if result.structured_content is not None:
        structured = json.dumps(result.structured_content, ensure_ascii=False)
        joined = "\n".join(parts).strip()
        if not parts:
            parts.append(structured)
        elif structured != joined and result.structured_content != {"result": joined}:
            parts.append(f"Structured output:\n{structured}")

    text = "\n".join(parts).strip() or "(empty MCP tool result)"
    if result.is_error and not text.startswith("Error:"):
        return f"Error: {text}"
    return text


class _ServerConnection:
    """Own one MCP SDK transport + ClientSession inside a dedicated asyncio task."""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self.state: McpServerState = "disabled" if not config.enabled else "connecting"
        self.error = ""
        self.discovered: tuple[mcp_types.Tool, ...] = ()
        self._session: ClientSession | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._reconnect_lock = asyncio.Lock()
        self._owner_task: asyncio.Task[None] | None = None

    def _is_alive(self) -> bool:
        return (
            self._session is not None
            and self.state == "connected"
            and (self._owner_task is None or not self._owner_task.done())
        )

    async def reconnect(self) -> bool:
        """Reconnect once under lock when the underlying transport has dropped."""
        async with self._reconnect_lock:
            if self._is_alive():
                return True
            if not self.config.enabled:
                return False
            await self.close()
            self._ready.clear()
            self._stop.clear()
            await self.connect()
            return self._is_alive()

    async def connect(self) -> None:
        if not self.config.enabled:
            self.state = "disabled"
            return
        self.state = "connecting"
        self.error = ""
        self._owner_task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self.config.connect_timeout_s)
        except asyncio.TimeoutError:
            self.state = "error"
            self.error = f"Timed out connecting after {self.config.connect_timeout_s:g}s"
            await self.close()

    async def _run(self) -> None:
        errlog: IO[str] | None = None
        try:
            async with AsyncExitStack() as stack:
                if self.config.transport == "stdio":
                    base_env = await shell_environment()
                    base_env.update(self.config.env)
                    params = StdioServerParameters(
                        command=self.config.command,
                        args=list(self.config.args),
                        env=base_env,
                        cwd=self.config.cwd,
                    )
                    errlog = stack.enter_context(
                        tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
                    )
                    read, write = await stack.enter_async_context(
                        stdio_client(params, errlog=errlog)
                    )
                elif self.config.transport == "streamable_http":
                    http_client = httpx2.AsyncClient(
                        headers=dict(self.config.headers) or None,
                        timeout=httpx2.Timeout(
                            self.config.timeout_s,
                            connect=self.config.connect_timeout_s,
                            read=max(self.config.timeout_s, 300.0),
                        ),
                        follow_redirects=True,
                    )
                    await stack.enter_async_context(http_client)
                    read, write = await stack.enter_async_context(
                        streamable_http_client(self.config.url, http_client=http_client)
                    )
                else:
                    read, write = await stack.enter_async_context(
                        sse_client(
                            self.config.url,
                            headers=dict(self.config.headers) or None,
                            timeout=self.config.connect_timeout_s,
                            sse_read_timeout=max(self.config.timeout_s, 300.0),
                        )
                    )

                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()

                discovered: list[mcp_types.Tool] = []
                cursor: str | None = None
                for _ in range(_MAX_LIST_PAGES):
                    page = await session.list_tools(
                        params=(
                            mcp_types.PaginatedRequestParams(cursor=cursor)
                            if cursor is not None
                            else None
                        )
                    )
                    discovered.extend(page.tools)
                    if not page.next_cursor:
                        break
                    cursor = page.next_cursor

                self._session = session
                self.discovered = tuple(sorted(discovered, key=lambda t: t.name))
                self.state = "connected"
                self._ready.set()
                await self._stop.wait()
        except asyncio.CancelledError:
            if not self._ready.is_set():
                if self.state != "error":
                    self.state = "error"
                    self.error = "Connection cancelled"
                self._ready.set()
            raise
        except Exception as exc:  # noqa: BLE001 - isolate bad server from app
            detail = f"{type(exc).__name__}: {exc}"
            if errlog is not None and not errlog.closed:
                try:
                    errlog.flush()
                    errlog.seek(0)
                    tail = errlog.read()[-_STDERR_TAIL_CHARS:].strip()
                    if tail:
                        detail = f"{detail} ({tail.splitlines()[-1]})"
                except (OSError, ValueError):
                    pass
            self.state = "error"
            self.error = detail
            self._ready.set()
        finally:
            self._session = None

    async def call_tool(self, tool_name: str, arguments: dict[str, object]) -> str:
        if not self._is_alive() and not await self.reconnect():
            reason = self.error or self.state
            return f"Error: MCP server '{self.config.name}' is not connected ({reason})"
        for attempt in range(2):
            session = self._session
            if session is None:
                break
            try:
                result = await asyncio.wait_for(
                    session.call_tool(tool_name, arguments=arguments),
                    timeout=self.config.timeout_s,
                )
            except asyncio.TimeoutError:
                return (
                    f"Error: MCP tool '{tool_name}' on server '{self.config.name}' "
                    f"timed out after {self.config.timeout_s:g}s"
                )
            except Exception as exc:  # noqa: BLE001 - return error text to model
                dropped = self._owner_task is not None and self._owner_task.done()
                if dropped:
                    self.state = "error"
                    self.error = f"{type(exc).__name__}: {exc}"
                    if attempt == 0 and await self.reconnect():
                        continue
                return (
                    f"Error: MCP server '{self.config.name}' tool '{tool_name}' "
                    f"failed: {type(exc).__name__}: {exc}"
                )
            return _format_call_result(result)
        reason = self.error or self.state
        return f"Error: MCP server '{self.config.name}' is not connected ({reason})"

    async def close(self) -> None:
        self._stop.set()
        task = self._owner_task
        self._owner_task = None
        if task is None or task.done():
            self._session = None
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=_CLOSE_GRACE_S)
        except (asyncio.TimeoutError, BaseException):
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 - cleanup must not raise
                    pass
        finally:
            self._session = None


class McpManager:
    """Manage MCP server connections and serve ``mcp_list`` / ``mcp_call``."""

    def __init__(
        self,
        config_path: Path | None = None,
        servers: Sequence[McpServerConfig] | None = None,
    ) -> None:
        self._config_path = config_path
        self._explicit_servers = tuple(servers) if servers is not None else None
        self._lock = asyncio.Lock()
        self._started = False
        self._configs: tuple[McpServerConfig, ...] = ()
        self._warnings: tuple[str, ...] = ()
        self._connections: dict[str, _ServerConnection] = {}

        if self._explicit_servers is not None:
            self._configs = self._explicit_servers
        elif self._config_path is not None:
            self._configs, self._warnings = load_mcp_config(self._config_path)

    @property
    def config_path(self) -> Path | None:
        """Path to ``mcp.json`` when path-backed, else None."""
        return self._config_path

    async def save_server(
        self,
        config: McpServerConfig,
        *,
        existing_name: str | None = None,
    ) -> tuple[str, ...]:
        """Persist an added/edited server to ``mcp.json`` and reload."""
        if self._config_path is None:
            raise RuntimeError("McpManager has no config_path")
        current = list(self._configs)
        names = [item.name for item in current]
        if existing_name is not None:
            index = next(
                (i for i, item in enumerate(current) if item.name == existing_name),
                None,
            )
            if index is None:
                raise ValueError(f"unknown MCP server '{existing_name}'")
            if config.name != existing_name and config.name in names:
                raise ValueError(f"MCP server '{config.name}' already exists")
            current[index] = config
        else:
            if config.name in names:
                raise ValueError(f"MCP server '{config.name}' already exists")
            current.append(config)
        save_mcp_config(self._config_path, current)
        return await self.reload()

    async def toggle_server(self, name: str, enabled: bool) -> tuple[str, ...]:
        """Persist a server's enabled flag to ``mcp.json`` and reload."""
        if self._config_path is None:
            raise RuntimeError("McpManager has no config_path")
        if not any(item.name == name for item in self._configs):
            raise ValueError(f"unknown MCP server '{name}'")
        current = [
            replace(item, enabled=enabled) if item.name == name else item
            for item in self._configs
        ]
        save_mcp_config(self._config_path, current)
        return await self.reload()

    async def delete_server(self, name: str) -> tuple[str, ...]:
        """Remove a server from ``mcp.json`` and reload."""
        if self._config_path is None:
            raise RuntimeError("McpManager has no config_path")
        if not any(item.name == name for item in self._configs):
            raise ValueError(f"unknown MCP server '{name}'")
        current = [item for item in self._configs if item.name != name]
        save_mcp_config(self._config_path, current)
        return await self.reload()

    async def start(self) -> tuple[str, ...]:
        """Connect all enabled servers once; returns non-fatal warnings."""
        async with self._lock:
            if self._started:
                return self._warnings
            self._started = True
            return await self._connect_current()

    async def reload(self) -> tuple[str, ...]:
        """Re-read ``mcp.json`` (if path-backed), recycle connections, reconnect."""
        async with self._lock:
            await self._close_connections()
            self._started = True
            return await self._connect_current()

    async def close(self) -> None:
        """Close every active server connection cleanly (idempotent)."""
        async with self._lock:
            await self._close_connections()
            self._started = False

    def configs(self) -> tuple[McpServerConfig, ...]:
        """Current validated server configs (for Settings UI editing)."""
        return self._configs

    def server_views(self) -> tuple[dict[str, object], ...]:
        """Configured servers merged with live runtime status as plain dicts."""
        status_by_name = {st.name: st for st in self.statuses()}
        result: list[dict[str, object]] = []
        for cfg in self._configs:
            st = status_by_name.get(cfg.name)
            state: McpServerState = (
                st.state
                if st is not None
                else ("disabled" if not cfg.enabled else "connecting")
            )
            item = asdict(cfg)
            item.pop("connect_timeout_s", None)
            item["state"] = state
            item["tools"] = (
                tuple(t.tool_name for t in st.tools) if st is not None else ()
            )
            item["error"] = st.error if st is not None else ""
            result.append(item)
        return tuple(result)

    def statuses(self) -> tuple[McpServerStatus, ...]:
        """Point-in-time status snapshot for every configured server."""
        if self._connections:
            return tuple(
                McpServerStatus(
                    name=conn.config.name,
                    transport=conn.config.transport,
                    state=conn.state,
                    tools=(
                        tuple(
                            McpToolInfo(
                                server=conn.config.name,
                                tool_name=t.name,
                                description=(t.description or "").strip(),
                            )
                            for t in conn.discovered
                        )
                        if conn.state == "connected"
                        else ()
                    ),
                    error=conn.error,
                    auto_approve=conn.config.auto_approve,
                )
                for conn in self._connections.values()
            )
        return tuple(
            McpServerStatus(
                name=cfg.name,
                transport=cfg.transport,
                state="disabled" if not cfg.enabled else "connecting",
                auto_approve=cfg.auto_approve,
            )
            for cfg in self._configs
        )

    def warnings(self) -> tuple[str, ...]:
        """Non-fatal config or startup warnings from the latest load/connect."""
        return self._warnings

    def is_auto_approved(self, server: str) -> bool:
        """Whether ``server`` is configured with ``auto_approve=True``."""
        conn = self._connections.get(server)
        return conn is not None and conn.config.auto_approve

    def status_summary(self) -> str:
        """Compact one-line summary of connected servers for ``<agent status>``."""
        entries: list[str] = []
        for name in sorted(self._connections):
            conn = self._connections[name]
            if conn.state != "connected":
                continue
            tool_names = [t.name for t in conn.discovered]
            if not tool_names:
                entries.append(f"{name} (0 tools)")
            elif len(tool_names) <= _STATUS_TOOL_PREVIEW:
                entries.append(f"{name} ({', '.join(tool_names)})")
            else:
                preview = ", ".join(tool_names[:_STATUS_TOOL_PREVIEW])
                entries.append(f"{name} ({len(tool_names)} tools: {preview}, ...)")
        return "; ".join(entries)

    def list_tools(
        self,
        *,
        server: str | None = None,
        tool: str | None = None,
        query: str | None = None,
    ) -> str:
        """Format discovered MCP tools and input schemas for the model."""
        connected = [
            self._connections[name]
            for name in sorted(self._connections)
            if self._connections[name].state == "connected"
        ]
        if not connected:
            return "No MCP servers are currently connected."

        if server is not None:
            target = self._connections.get(server)
            if target is None or target.state != "connected":
                available = ", ".join(c.config.name for c in connected)
                return (
                    f"Error: MCP server '{server}' is not connected. "
                    f"Connected servers: {available}"
                )
            connected = [target]

        needle = query.strip().casefold() if query else ""
        matches: list[tuple[str, mcp_types.Tool]] = []
        for conn in connected:
            for item in conn.discovered:
                if tool is not None and item.name != tool:
                    continue
                if needle:
                    haystack = (
                        f"{conn.config.name} {item.name} {item.description or ''}"
                    ).casefold()
                    if needle not in haystack:
                        continue
                matches.append((conn.config.name, item))

        if not matches:
            return "No matching MCP tools found."

        include_schema = (
            server is not None
            or tool is not None
            or bool(needle)
            or len(matches) <= _INLINE_SCHEMA_LIMIT
        )
        blocks: list[str] = []
        for srv_name, item in matches:
            desc = (item.description or "").strip()
            header = f"{srv_name} / {item.name}"
            if desc:
                header = f"{header} — {desc}"
            if include_schema:
                schema = json.dumps(
                    _normalize_schema(item.input_schema), ensure_ascii=False
                )
                blocks.append(f"{header}\nparameters: {schema}")
            else:
                blocks.append(header)

        if not include_schema:
            blocks.append(
                "\nCall mcp_list with `server`, `tool`, or `query` to inspect full input schemas."
            )
        return "\n\n".join(blocks)

    async def call_tool(
        self,
        server: str,
        tool: str,
        arguments: dict[str, object] | None = None,
    ) -> str:
        """Invoke ``tool`` on connected MCP ``server`` and return text output."""
        conn = self._connections.get(server)
        if conn is None:
            connected = sorted(
                n for n, c in self._connections.items() if c.state == "connected"
            )
            hint = f" Connected servers: {', '.join(connected)}" if connected else ""
            return f"Error: unknown MCP server '{server}'.{hint}"
        if not conn._is_alive() and not await conn.reconnect():
            return f"Error: MCP server '{server}' is not connected ({conn.error or conn.state})"
        spec = next((item for item in conn.discovered if item.name == tool), None)
        if spec is None:
            return (
                f"Error: unknown tool '{tool}' on MCP server '{server}'. "
                "Use mcp_list to inspect available tools."
            )
        args = arguments or {}
        validation_error = _validate_mcp_arguments(spec.input_schema, args)
        if validation_error is not None:
            return validation_error
        return await conn.call_tool(tool, args)

    async def _connect_current(self) -> tuple[str, ...]:
        warnings: list[str] = []
        if self._explicit_servers is not None:
            configs = self._explicit_servers
        elif self._config_path is not None:
            configs, load_warnings = load_mcp_config(self._config_path)
            warnings.extend(load_warnings)
        else:
            configs = ()

        self._configs = configs
        connections = {cfg.name: _ServerConnection(cfg) for cfg in configs}
        self._connections = connections

        enabled = [conn for conn in connections.values() if conn.config.enabled]
        if enabled:
            await asyncio.gather(*(conn.connect() for conn in enabled))

        for name in sorted(connections):
            conn = connections[name]
            if conn.state == "error" and conn.error:
                warnings.append(f"MCP server '{name}': {conn.error}")

        self._warnings = tuple(warnings)
        return self._warnings

    async def _close_connections(self) -> None:
        connections = list(self._connections.values())
        self._connections = {}
        if connections:
            await asyncio.gather(*(conn.close() for conn in connections))
