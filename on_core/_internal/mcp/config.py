"""MCP server configuration DTOs and atomic ``mcp.json`` persistence."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

__all__ = [
    "MCP_CONNECT_TIMEOUT_DEFAULT",
    "MCP_CONNECT_TIMEOUT_MAX",
    "MCP_TIMEOUT_DEFAULT",
    "MCP_TIMEOUT_MAX",
    "MCP_TRANSPORT_CHOICES",
    "McpServerConfig",
    "McpServerState",
    "McpServerStatus",
    "McpToolInfo",
    "McpTransport",
    "load_mcp_config",
    "parse_mcp_server_spec",
    "save_mcp_config",
]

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
class McpServerConfig:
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


def _parse_server(name: str, raw: object) -> McpServerConfig:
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

    return McpServerConfig(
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


def parse_mcp_server_spec(spec: Mapping[str, object]) -> McpServerConfig:
    """Validate a plain-dict MCP server spec into an ``McpServerConfig``."""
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

    return McpServerConfig(
        name=str(spec.get("name", "")).strip(),
        transport=transport,
        command=str(spec.get("command", "")).strip() if transport == "stdio" else "",
        args=args if transport == "stdio" else (),
        env=_parse_pairs(spec.get("env"), "env") if transport == "stdio" else (),
        cwd=cwd if transport == "stdio" else None,
        url=str(spec.get("url", "")).strip() if transport != "stdio" else "",
        headers=(
            _parse_pairs(spec.get("headers"), "headers")
            if transport != "stdio"
            else ()
        ),
        enabled=bool(spec.get("enabled", True)),
        auto_approve=bool(spec.get("auto_approve", False)),
        timeout_s=float(raw_timeout),
    )


def load_mcp_config(path: Path) -> tuple[tuple[McpServerConfig, ...], tuple[str, ...]]:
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
    if not isinstance(data, Mapping):
        return (), (f"Invalid MCP config ({path.name}): root must be a JSON object",)

    raw_servers = data.get("mcpServers", {})
    if not isinstance(raw_servers, Mapping):
        return (), (f"Invalid MCP config ({path.name}): mcpServers must be a JSON object",)

    configs: list[McpServerConfig] = []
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


def save_mcp_config(path: Path, servers: Sequence[McpServerConfig]) -> None:
    """Atomically write ``servers`` to ``mcp.json`` (0600), preserving other keys."""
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

    payload: dict[str, object] = {}
    try:
        existing: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        existing = None
    if isinstance(existing, dict):
        payload.update(existing)
    payload["mcpServers"] = serialized

    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
