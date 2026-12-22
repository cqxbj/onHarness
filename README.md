# onHarness

**Harness the model. Own the loop.**

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&amp;logoColor=white&amp;style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Flet-1.x-02569B?style=flat-square" alt="Flet 1.x">
  <img src="https://img.shields.io/badge/API-OpenAI--compatible-412991?style=flat-square" alt="OpenAI-compatible APIs">
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" alt="MIT License">
  <img src="https://img.shields.io/badge/status-early%20development-orange?style=flat-square" alt="Early development">
</p>

A local-first coding-agent harness built from scratch in Python with a Flet
desktop app on top — driving any OpenAI-compatible model through a streaming
agent loop with tools, permissions, memory, todos, hooks, subagents, skills,
MCP, and session persistence.

<p align="center">
  <img src="assets/home.png" alt="onHarness desktop app" width="860">
</p>

## Architecture

```text
+----------------------------------------------------------+
|                   Host / Desktop / TUI                   |
+--------------------+----------------+--------------------+
                     |                ^
   Engine / Session  |                |  events / requests
   views.*Spec       |                |  (on_core.events)
                     v                |
+----------------------------------------------------------+
|  on_core (public API: Engine, Session, events, views)    |
|                                                          |
|       +------------------------------------------+       |
|       |         Engine (app coordinator)         |       |
|       |   Engine.local()  |  Engine.ephemeral()  |       |
|       +--------------------+---------------------+       |
|                            | creates                     |
|                            v                             |
|       +------------------------------------------+       |
|       |      Session (conversation handle)       |       |
|       +------------------------------------------+       |
+----------------------------+-----------------------------+
                             |
                             v
+----------------------------------------------------------+
|  on_core/_internal                                       |
|                                                          |
|  primitives -> state -> actions/model -> input           |
|                             -> guards -> loop            |
|                            |                             |
|                            v                             |
|  LLM · Messages · Schemas · Memory · Tools · Permissions |
|  Skills · MCP · Hooks · Subagent · Queue · Persistence   |
+----------------------------------------------------------+
```

`on_core` is decoupled from any UI framework and exposes five symbols from its
root package: `Engine`, `Session`, `events`, `views`, and `__version__`.
Queries, typed input specs, events, and interactive callback contracts use
frozen dataclasses from `on_core.views` and `on_core.events`. Frontends manage
app-level lifecycle and create conversations through `Engine`:

- `Engine.local(data_dir=None)` (default, alias `Engine()`) persists all data
  to `.on-harness/` or a custom `data_dir`.
- `Engine.ephemeral(config=views.EngineInput(...))` runs purely in memory
  with zero local disk footprint.
- Individual sessions on a local engine can bind a one-off, non-persisted
  endpoint via `create_session(ws, connection=..., model=...)`, switch models
  dynamically via `engine.list_models(name)` / `session.set_connection(name, model=...)`, or
  call `session.set_ephemeral_connection(ConnectionInput(...), model=...)`.

All internal implementation stays behind `on_core/_internal` in downward-only
layers. See [ARCHITECTURE.md](ARCHITECTURE.md) (English) or
[ARCHITECTURE.zh-CN.md](ARCHITECTURE.zh-CN.md) (中文) for the full architecture
diagram, calling guide, and event reference.

## Features

- **Agent loop & built-in tools.** Streaming responses with `read`, `write`,
  `edit`, `multi_edit` (ordered, all-or-nothing multi-place edits), `glob`,
  `grep`, `shell` (bounded output with overflow spill and
  cancellation), `todo` (session task checklist), and `ask_user` (structured
  interactive prompts).
- **Modes & permissions.** `plan` (read-only), `confirm` (workspace edits;
  shell commands, MCP calls, and outside-workspace targets ask for approval),
  and `auto` (autonomous execution under rules), with serialized parallel
  confirmations, session-scoped approvals, and live-reloaded `permissions.json`
  rules.
- **Long-term memory.** Per-record JSON memories (`user` or `project` scope)
  under `memories/`, managed in **Settings → Memory** or via the agent's
  `memory_search` and `memory_write` tools.
- **Opt-in web access.** Per-session **Web** toggle (off by default) enabling
  read-only `web_search` and `web_fetch` in parallel.
- **Subagents & hooks.** Isolated child sessions (`explore` read-only agent)
  running in parallel batches, plus app-global hooks (`session_start`,
  `session_stop`, `pre_tool_use`, `post_tool_use`, `pre_compact`, `stop`) with
  veto support on `pre_tool_use` and `pre_compact`.
- **Skills, project instructions & compaction.** Workspace `AGENTS.md`,
  on-demand project/user skills (`/skill/<name>`), `@file` mentions, and
  automatic/manual context compaction.
- **MCP client.** External `stdio` / `streamable_http` / `sse` MCP servers via
  `mcp.json` or **Settings → MCP**, exposed through `mcp_list` and `mcp_call`.
- **Session persistence & Desktop UI.** Atomic JSON session persistence,
  multi-conversation tabs, streaming reasoning/tool cards, floating Todo panel,
  approval diffs, and an isolated Playwright Chromium browser driven by a
  unified `browser` tool (separate per-session Browser toggle; text
  accessibility snapshots with click/type/scroll/tabs actions).

## Getting started

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python -m on_desktop
```

On first launch, open **Settings → Connection** to add a provider connection
(OpenCode, DeepSeek, OpenAI, or any OpenAI-compatible endpoint). Shell command
rules can be inspected and customized in **Settings → Permissions** or directly
in `permissions.json`.

Runtime data is stored in `.on-harness/` inside the repository (or the
platform user directory in packaged builds):

- `config.json` — connections and context limits
- `desktop.json` — window, theme, and UI preferences
- `mcp.json` — MCP servers
- `permissions.json` — shell `deny` / `confirm` rules
- `memories/`, `skills/`, `sessions/`, `browsers/`, `browser-profile/` — long-term memories, skills, saved conversations, and isolated Chromium data

## License

MIT — see [LICENSE](LICENSE) for details.
