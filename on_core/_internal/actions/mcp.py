"""Internal mcp module: one feature in one file (data, rules, storage, entry)."""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Literal, cast

import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp import types as mcp_types
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from ..primitives import persistence as _persistence
from ..primitives.persistence import write_json
from ..primitives.shell_env import shell_environment

McpTransport = Literal["stdio", "streamable_http", "sse"]
McpServerState = Literal["disabled", "connecting", "connected", "error"]

MCP_TRANSPORT_CHOICES: tuple[McpTransport, ...] = (
    "stdio",
    "streamable_http",
    "sse",
)
MCP_TIMEOUT_DEFAULT = 60.0
MCP_TIMEOUT_MAX = 600.0
MCP_CONNECT_TIMEOUT_DEFAULT = 15.0
MCP_CONNECT_TIMEOUT_MAX = 120.0


@dataclass(frozen=True)
class McpServerInternal:
    """Validated configuration for one MCP server."""

    name: str
    transport: McpTransport
    command: str = ""
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None
    url: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    enabled: bool = True
    auto_approve: bool = False
    timeout_s: float = MCP_TIMEOUT_DEFAULT
    connect_timeout_s: float = MCP_CONNECT_TIMEOUT_DEFAULT

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("MCP server name must be a non-empty string")
        if self.transport not in MCP_TRANSPORT_CHOICES:
            raise ValueError(f"unknown MCP transport '{self.transport}'")
        if self.transport == "stdio":
            if not self.command.strip():
                raise ValueError(f"stdio MCP server '{self.name}' requires command")
        else:
            if not self.url.strip():
                raise ValueError(f"{self.transport} MCP server '{self.name}' requires url")
        if not (1.0 <= self.timeout_s <= MCP_TIMEOUT_MAX):
            raise ValueError(
                f"timeout_s for '{self.name}' must be between 1 and {int(MCP_TIMEOUT_MAX)}"
            )
        if not (1.0 <= self.connect_timeout_s <= MCP_CONNECT_TIMEOUT_MAX):
            raise ValueError(
                f"connect_timeout_s for '{self.name}' must be between 1 and "
                f"{int(MCP_CONNECT_TIMEOUT_MAX)}"
            )


@dataclass(frozen=True)
class McpToolInfo:
    """Host-visible metadata for one discovered MCP tool."""

    server: str
    tool_name: str
    description: str = ""


@dataclass(frozen=True)
class McpServerStatus:
    """Point-in-time connection status for one configured MCP server."""

    name: str
    transport: McpTransport
    state: McpServerState
    tools: tuple[McpToolInfo, ...] = ()
    error: str = ""
    auto_approve: bool = False


def _positive_number(value: object, upper: float, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be a number")
    num = float(value)
    if not (1.0 <= num <= upper):
        raise ValueError(f"must be between 1 and {int(upper)}")
    return num


def _string_pairs(value: object, label: str) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    pairs: list[tuple[str, str]] = []
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(item, str):
            raise ValueError(f"{label} entries must be non-empty string keys and string values")
        pairs.append((key, item))
    return tuple(pairs)


def _parse_server(name: str, raw: object) -> McpServerInternal:
    if not isinstance(raw, Mapping):
        raise ValueError("server entry must be a JSON object")

    raw_command = raw.get("command")
    raw_url = raw.get("url")
    command = raw_command.strip() if isinstance(raw_command, str) else ""
    url = raw_url.strip() if isinstance(raw_url, str) else ""
    if raw_command is not None and not isinstance(raw_command, str):
        raise ValueError("command must be a string")
    if raw_url is not None and not isinstance(raw_url, str):
        raise ValueError("url must be a string")

    raw_transport = raw.get("transport", raw.get("type"))
    if raw_transport is None:
        if command and url:
            raise ValueError("specify either command or url, not both")
        if command:
            transport: McpTransport = "stdio"
        elif url:
            transport = "streamable_http"
        else:
            raise ValueError("requires command (stdio) or url (http/sse)")
    elif raw_transport in ("http", "streamable_http", "streamable-http"):
        transport = "streamable_http"
    elif raw_transport == "stdio":
        transport = "stdio"
    elif raw_transport == "sse":
        transport = "sse"
    else:
        raise ValueError(f"unsupported transport {raw_transport!r}")

    raw_args = raw.get("args", ())
    if not isinstance(raw_args, list) or not all(isinstance(a, str) for a in raw_args):
        if raw_args != ():
            raise ValueError("args must be a list of strings")
    args = tuple(raw_args) if isinstance(raw_args, list) else ()

    raw_cwd = raw.get("cwd")
    if raw_cwd is not None and not isinstance(raw_cwd, str):
        raise ValueError("cwd must be a string")
    cwd = raw_cwd.strip() if isinstance(raw_cwd, str) and raw_cwd.strip() else None

    enabled = raw.get("enabled", True)
    auto_approve = raw.get("auto_approve", False)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    if not isinstance(auto_approve, bool):
        raise ValueError("auto_approve must be a boolean")

    return McpServerInternal(
        name=name,
        transport=transport,
        command=command,
        args=args,
        env=_string_pairs(raw.get("env"), "env"),
        cwd=cwd,
        url=url,
        headers=_string_pairs(raw.get("headers"), "headers"),
        enabled=enabled,
        auto_approve=auto_approve,
        timeout_s=_positive_number(raw.get("timeout"), MCP_TIMEOUT_MAX, MCP_TIMEOUT_DEFAULT),
        connect_timeout_s=_positive_number(
            raw.get("connect_timeout"),
            MCP_CONNECT_TIMEOUT_MAX,
            MCP_CONNECT_TIMEOUT_DEFAULT,
        ),
    )


def _parse_pairs(raw: object, field: str) -> tuple[tuple[str, str], ...]:
    """Accept a mapping or sequence of ``(key, value)`` string pairs."""
    if raw is None:
        return ()
    if isinstance(raw, Mapping):
        return tuple((str(k), str(v)) for k, v in raw.items())
    if isinstance(raw, (tuple, list)):
        pairs: list[tuple[str, str]] = []
        for item in raw:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise ValueError(f"'{field}' entries must be (key, value) pairs")
            pairs.append((str(item[0]), str(item[1])))
        return tuple(pairs)
    raise ValueError(f"'{field}' must be a mapping or sequence of pairs")


_MCP_SERVER_FIELDS = (
    "name",
    "transport",
    "command",
    "args",
    "env",
    "cwd",
    "url",
    "headers",
    "enabled",
    "auto_approve",
    "timeout_s",
)


def parse_mcp_server_spec(spec: Mapping[str, object]) -> McpServerInternal:
    """Validate a plain-dict MCP server spec into an ``McpServerInternal``."""
    if not isinstance(spec, Mapping):
        raise ValueError("MCP server spec must be a mapping")
    unknown = sorted(str(key) for key in spec if key not in _MCP_SERVER_FIELDS)
    if unknown:
        raise ValueError(f"unknown MCP server field(s): {', '.join(unknown)}")
    raw_transport = str(spec.get("transport", "stdio"))
    if raw_transport not in MCP_TRANSPORT_CHOICES:
        raise ValueError(f"unknown MCP transport '{raw_transport}'")
    transport = cast(McpTransport, raw_transport)

    raw_args = spec.get("args", ())
    if raw_args is None:
        args: tuple[str, ...] = ()
    elif isinstance(raw_args, (tuple, list)):
        args = tuple(str(item) for item in raw_args)
    else:
        raise ValueError("'args' must be a sequence of strings")

    raw_cwd = spec.get("cwd")
    cwd = str(raw_cwd).strip() if isinstance(raw_cwd, str) and raw_cwd.strip() else None

    raw_timeout = spec.get("timeout_s", MCP_TIMEOUT_DEFAULT)
    if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
        raise ValueError("'timeout_s' must be a number")

    return McpServerInternal(
        name=str(spec.get("name", "")).strip(),
        transport=transport,
        command=str(spec.get("command", "")).strip() if transport == "stdio" else "",
        args=args if transport == "stdio" else (),
        env=_parse_pairs(spec.get("env"), "env") if transport == "stdio" else (),
        cwd=cwd if transport == "stdio" else None,
        url=str(spec.get("url", "")).strip() if transport != "stdio" else "",
        headers=(_parse_pairs(spec.get("headers"), "headers") if transport != "stdio" else ()),
        enabled=bool(spec.get("enabled", True)),
        auto_approve=bool(spec.get("auto_approve", False)),
        timeout_s=float(raw_timeout),
    )


def parse_mcp_config_mapping(
    data: Mapping[str, object],
) -> tuple[tuple[McpServerInternal, ...], tuple[str, ...]]:
    """Validate the parsed ``mcp.json`` mapping into configs and warnings."""
    raw_servers = data.get("mcpServers", {})
    if not isinstance(raw_servers, Mapping):
        raise ValueError("mcpServers must be a JSON object")

    configs: list[McpServerInternal] = []
    warnings: list[str] = []
    for raw_name, raw_entry in raw_servers.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            warnings.append("Skipped MCP server with empty name")
            continue
        name = raw_name.strip()
        try:
            configs.append(_parse_server(name, raw_entry))
        except ValueError as exc:
            warnings.append(f"Skipped MCP server '{name}': {exc}")
    return tuple(configs), tuple(warnings)


def serialize_mcp_servers(
    servers: Sequence[McpServerInternal],
) -> dict[str, dict[str, object]]:
    """Serialize configs into the ``mcpServers`` JSON object."""
    seen: set[str] = set()
    serialized: dict[str, dict[str, object]] = {}
    for cfg in servers:
        name = cfg.name.strip()
        if name in seen:
            raise ValueError(f"duplicate MCP server name '{name}'")
        seen.add(name)
        entry: dict[str, object] = {"transport": cfg.transport}
        if cfg.transport == "stdio":
            entry["command"] = cfg.command
            if cfg.args:
                entry["args"] = list(cfg.args)
            if cfg.cwd:
                entry["cwd"] = cfg.cwd
            if cfg.env:
                entry["env"] = dict(cfg.env)
        else:
            entry["url"] = cfg.url
            if cfg.headers:
                entry["headers"] = dict(cfg.headers)
        entry["enabled"] = cfg.enabled
        entry["auto_approve"] = cfg.auto_approve
        if cfg.timeout_s != MCP_TIMEOUT_DEFAULT:
            entry["timeout"] = int(cfg.timeout_s) if cfg.timeout_s.is_integer() else cfg.timeout_s
        if cfg.connect_timeout_s != MCP_CONNECT_TIMEOUT_DEFAULT:
            entry["connect_timeout"] = (
                int(cfg.connect_timeout_s)
                if cfg.connect_timeout_s.is_integer()
                else cfg.connect_timeout_s
            )
        serialized[name] = entry
    return serialized


def load_mcp_config(
    path: Path,
) -> tuple[tuple[McpServerInternal, ...], tuple[str, ...]]:
    """Read ``mcp.json`` and return ``(valid_configs, warnings)``.

    Missing files return empty configs with no warnings. Malformed server
    entries are skipped individually so other servers keep working.
    """
    if not path.exists():
        return (), ()
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        return (), (f"Could not read MCP config ({path.name}): {exc}",)
    if not isinstance(data, dict):
        return (), (f"Invalid MCP config ({path.name}): root must be a JSON object",)
    try:
        return parse_mcp_config_mapping(data)
    except ValueError as exc:
        return (), (f"Invalid MCP config ({path.name}): {exc}",)


def is_server_auto_approved(server: str, path: Path | None = None) -> bool:
    """Whether ``server`` is configured with ``auto_approve=True``."""
    configs, _warnings = load_mcp_config(_persistence.mcp_path() if path is None else path)
    return any(cfg.name == server and cfg.auto_approve for cfg in configs)


def save_mcp_config(path: Path, servers: Sequence[McpServerInternal]) -> None:
    """Atomically write ``servers`` to ``mcp.json`` (0600), preserving other keys."""
    write_json(
        path,
        {"mcpServers": serialize_mcp_servers(servers)},
        mode="merge",
    )


_MAX_LIST_PAGES = 20
_CLOSE_GRACE_S = 5.0
_STDERR_TAIL_CHARS = 400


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


def _validate_mcp_arguments(schema: object, arguments: Mapping[str, object]) -> str | None:
    """Lightweight preflight check for required keys and top-level JSON types."""
    if not isinstance(schema, Mapping):
        return None
    required = schema.get("required")
    if isinstance(required, list):
        missing = [key for key in required if isinstance(key, str) and key not in arguments]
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
                    f"Error: MCP argument '{key}' expected {expected}, got {type(value).__name__}"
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

    def __init__(self, config: McpServerInternal) -> None:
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
        except TimeoutError:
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
            except TimeoutError:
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
        except (TimeoutError, BaseException):
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 - cleanup must not raise
                    pass
        finally:
            self._session = None


_INLINE_SCHEMA_LIMIT = 10


def _server_index(configs: Sequence[McpServerInternal], name: str) -> int:
    for index, item in enumerate(configs):
        if item.name == name:
            return index
    raise ValueError(f"unknown MCP server '{name}'")


class McpManager:
    """Manage MCP server connections and serve ``mcp_list`` / ``mcp_call``."""

    def __init__(
        self,
        config_path: Path | None = None,
        servers: Sequence[McpServerInternal] | None = None,
    ) -> None:
        self._config_path = config_path
        self._explicit_servers = tuple(servers) if servers is not None else None
        self._lock = asyncio.Lock()
        self._started = False
        self._configs: tuple[McpServerInternal, ...] = ()
        self._warnings: tuple[str, ...] = ()
        self._connections: dict[str, _ServerConnection] = {}

        self._configs, self._warnings = self._read_config()

    def _read_config(self) -> tuple[tuple[McpServerInternal, ...], tuple[str, ...]]:
        if self._explicit_servers is not None:
            return self._explicit_servers, ()
        if self._config_path is not None:
            return load_mcp_config(self._config_path)
        return (), ()

    @property
    def config_path(self) -> Path | None:
        """Path to ``mcp.json`` when path-backed, else None."""
        return self._config_path

    async def save_server_spec(
        self,
        spec: Mapping[str, object],
        *,
        existing_name: str | None = None,
    ) -> tuple[str, ...]:
        """Validate a plain-dict server spec and persist/reload it."""
        return await self.save_server(parse_mcp_server_spec(spec), existing_name=existing_name)

    async def save_server(
        self,
        config: McpServerInternal,
        *,
        existing_name: str | None = None,
    ) -> tuple[str, ...]:
        """Persist an added/edited server (or update in-memory when pathless) and reload."""
        if self._config_path is None:
            current = list(self._configs)
        else:
            disk_configs, _ = load_mcp_config(self._config_path)
            current = list(disk_configs)
        names = {item.name for item in current}
        if existing_name is not None:
            index = _server_index(current, existing_name)
            if config.name != existing_name and config.name in names:
                raise ValueError(f"MCP server '{config.name}' already exists")
            current[index] = config
        else:
            if config.name in names:
                raise ValueError(f"MCP server '{config.name}' already exists")
            current.append(config)

        if self._config_path is None:
            self._explicit_servers = tuple(current)
        else:
            save_mcp_config(self._config_path, current)
        return await self.reload()

    async def toggle_server(self, name: str, enabled: bool) -> tuple[str, ...]:
        """Update a server's enabled flag (persisting when path-backed) and reload."""
        if self._config_path is None:
            current = list(self._configs)
        else:
            disk_configs, _ = load_mcp_config(self._config_path)
            current = list(disk_configs)
        index = _server_index(current, name)
        current[index] = replace(current[index], enabled=enabled)
        if self._config_path is None:
            self._explicit_servers = tuple(current)
        else:
            save_mcp_config(self._config_path, current)
        return await self.reload()

    async def delete_server(self, name: str) -> tuple[str, ...]:
        """Remove a server (persisting when path-backed) and reload."""
        if self._config_path is None:
            current = list(self._configs)
        else:
            disk_configs, _ = load_mcp_config(self._config_path)
            current = list(disk_configs)
        index = _server_index(current, name)
        del current[index]
        if self._config_path is None:
            self._explicit_servers = tuple(current)
        else:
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

    def configs(self) -> tuple[McpServerInternal, ...]:
        """Current validated server configs (for Settings UI editing)."""
        return self._configs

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
        return any(cfg.name == server and cfg.auto_approve for cfg in self._configs)

    def auto_approved_servers(self) -> tuple[str, ...]:
        """Names of configured MCP servers with ``auto_approve=True``."""
        return tuple(cfg.name for cfg in self._configs if cfg.auto_approve)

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
                    f"Error: MCP server '{server}' is not connected. Connected servers: {available}"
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
                schema = json.dumps(_normalize_schema(item.input_schema), ensure_ascii=False)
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
            connected = sorted(n for n, c in self._connections.items() if c.state == "connected")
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
        configs, load_warnings = self._read_config()
        warnings: list[str] = list(load_warnings)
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
